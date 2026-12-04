#!/usr/bin/env python3
"""Capture and publish an AI-assisted Project task execution.

The local state file is the assembly point. Project remains the destination and
the task conversation is the attachment boundary; this script has no Warehouse
dependency.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import sys
import uuid
from pathlib import Path
from typing import Any

from project_agent_context import (
    add_agent_arguments,
    context_from_args,
    ensure_state_agent_context,
    merge_state_agent_context,
    primary_model,
)
from project_api import ProjectApiError, ensure_task_dialog_id, load_config, request_api, request_upload
from project_task_binding import execution_output_dir, execution_state_path, lifecycle_state_path


SCHEMA = "yeying.project.execution-archive.v1"
REDACTED = "[REDACTED]"
SENSITIVE_KEY_PARTS = {
    "authorization",
    "access",
    "api",
    "app",
    "cookie",
    "password",
    "private",
    "secret",
    "token",
    "key",
    "ak",
    "sk",
}
SENSITIVE_VALUE = re.compile(
    r"(?i)(bearer\s+[A-Za-z0-9._~+/=-]+|(?:sk|ak|token|password|secret|api[_-]?key)\s*[:=]\s*[^\s,;]+)"
)


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def default_execution_state_path(workdir: Path, task_id: int) -> Path:
    return execution_state_path(workdir, task_id)


def default_execution_output_dir(workdir: Path, task_id: int) -> Path:
    return execution_output_dir(workdir, task_id)


def redact(value: Any, key: str = "") -> Any:
    """Remove credentials from nested records while preserving useful structure."""
    normalized_key = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(key)).replace("-", "_").lower()
    key_parts = set(normalized_key.split("_"))
    sensitive_exact = {"authorization", "cookie", "password", "secret", "token", "ak", "sk"}
    sensitive_compound = {"access_token", "api_key", "app_key", "private_key", "secret_key", "access_key"}
    if normalized_key in sensitive_exact or normalized_key in sensitive_compound or key_parts.intersection(SENSITIVE_KEY_PARTS - {"access", "api", "app", "private", "key"}):
        return REDACTED
    if isinstance(value, dict):
        return {str(k): redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(item, key) for item in value]
    if isinstance(value, str):
        return SENSITIVE_VALUE.sub(REDACTED, value)
    return value


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ProjectApiError(f"无法读取 JSON 文件 {path}: {exc}") from exc


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def attach_lifecycle(state: dict[str, Any], lifecycle_file: Path | None = None) -> dict[str, Any]:
    """Attach a task-bound lifecycle snapshot without carrying local paths into the archive."""
    selected = lifecycle_file or (Path(state["lifecycle_file"]) if state.get("lifecycle_file") else None)
    if not selected:
        return state
    lifecycle = read_json(selected)
    if not isinstance(lifecycle, dict):
        raise ProjectApiError("生命周期快照必须是 JSON 对象")
    if int(lifecycle.get("project_id") or 0) != int(state["project_id"]) or int(lifecycle.get("task_id") or 0) != int(state["task_id"]):
        raise ProjectApiError("生命周期快照的 Project/Task 与执行归档绑定不一致")
    state["lifecycle"] = redact(lifecycle)
    return state


def load_state(path: Path) -> dict[str, Any]:
    state = read_json(path)
    if not isinstance(state, dict) or state.get("schema") != SCHEMA:
        raise ProjectApiError(f"状态文件不是 {SCHEMA}: {path}")
    return state


def content_from_args(args: argparse.Namespace) -> Any:
    if args.record_file:
        return read_json(args.record_file)
    content: Any = args.content
    if args.content_file:
        content = args.content_file.read_text(encoding="utf-8")
    if content is None:
        raise ProjectApiError("append 需要 --record-file、--content 或 --content-file")
    record: dict[str, Any] = {"role": args.role, "content": content, "kind": args.kind}
    if args.metadata:
        try:
            record["metadata"] = json.loads(args.metadata)
        except json.JSONDecodeError as exc:
            raise ProjectApiError("--metadata 必须是有效 JSON") from exc
    return record


def render_content(value: Any) -> str:
    if isinstance(value, str):
        return value
    return "```json\n" + json.dumps(value, ensure_ascii=False, indent=2) + "\n```"


def render_collapsed(label: str, value: Any) -> list[str]:
    """Keep the archive index readable while preserving every captured record."""
    return [
        "<details>",
        f"<summary>{label}</summary>",
        "",
        render_content(value),
        "",
        "</details>",
        "",
    ]


def client_session_metadata(state: dict[str, Any]) -> dict[str, Any]:
    supplied = state.get("client_session_id")
    if isinstance(supplied, str) and supplied.strip():
        return {
            "clientSessionId": supplied.strip(),
            "clientSessionIdStatus": "captured",
        }

    manifest = state.get("manifest")
    if isinstance(manifest, dict):
        manifest_id = manifest.get("clientSessionId")
        if isinstance(manifest_id, str) and manifest_id.strip():
            return {
                "clientSessionId": manifest_id.strip(),
                "clientSessionIdStatus": "captured",
            }

    session_ids = set()
    for record in state.get("records", []):
        metadata = record.get("metadata") if isinstance(record, dict) else None
        session_id = metadata.get("session_id") if isinstance(metadata, dict) else None
        if isinstance(session_id, str) and session_id.strip():
            session_ids.add(session_id.strip())

    if len(session_ids) == 1:
        return {
            "clientSessionId": next(iter(session_ids)),
            "clientSessionIdStatus": "captured",
        }
    if session_ids:
        return {
            "clientSessionIdStatus": "multiple_candidates",
            "clientSessionCandidates": sorted(session_ids),
        }
    return {"clientSessionIdStatus": "not_captured"}


def format_client_session_id(metadata: dict[str, Any]) -> str:
    session_id = metadata.get("clientSessionId")
    if isinstance(session_id, str) and session_id:
        return f"`{session_id}`"
    candidates = metadata.get("clientSessionCandidates")
    if isinstance(candidates, list) and candidates:
        values = "、".join(f"`{value}`" for value in candidates)
        return f"存在多个候选值，需要人工确认。{values}"
    return "未采集"


def format_models(agent: dict[str, Any]) -> str:
    models = [item for item in agent.get("models", []) if item.get("id")]
    if not models:
        reason = agent.get("model_missing_reason")
        if reason == "host did not expose the active model":
            reason = "宿主未提供当前模型 ID"
        return f"未采集（{reason}）" if reason else "未采集"
    labels = []
    for model in models:
        role = "主模型" if model.get("role") == "primary" else "参与模型"
        labels.append(f"`{model['id']}`（{role}）")
    return "、".join(labels)


def render_markdown(state: dict[str, Any]) -> str:
    agent = ensure_state_agent_context(state)
    session = client_session_metadata(state)
    lifecycle = state.get("lifecycle") or {}
    state_labels = {
        "running": "进行中",
        "succeeded": "已完成",
        "incomplete": "未完整采集",
    }
    complete_label = "是" if state.get("complete") else "否"
    missing_items = "、".join(state.get("missing", [])) or "无"
    lines = [
        "# Project 任务执行记录",
        "",
        f"- Project 任务 `{state['project_id']} / {state['task_id']}`",
        f"- 执行批次 `{state['execution_id']}`",
        f"- 执行工具 `{agent.get('source_tool') or '未提供'}`",
        f"- 客户端会话 ID {format_client_session_id(session)}",
        f"- 执行模型 {format_models(agent)}",
        f"- 客户端版本 `{agent.get('client_version') or '未提供'}`",
        f"- 生命周期阶段 `{lifecycle.get('stage') or '未记录'}`",
        f"- 开始时间 `{state['started_at']}`",
        f"- 结束时间 `{state.get('finished_at') or '进行中'}`",
        f"- 执行状态 `{state_labels.get(state.get('status'), state.get('status', '未知'))}`",
        "",
        "## 归档完整性",
        "",
        f"- 完整采集 `{complete_label}`",
        f"- 未采集内容 `{missing_items}`",
        "",
        f"- 已记录会话条目 `{len(state.get('records', []))}`。展开条目可查看脱敏后的消息和工具事件。",
        "",
    ]
    if state.get("summary"):
        lines += ["## 工作摘要", "", str(state["summary"]), ""]
    if state.get("result"):
        lines += ["## 执行结果", "", render_content(state["result"]), ""]
    if state.get("lifecycle"):
        lines += ["## 研发生命周期详情", ""]
        lines += render_collapsed("展开结构化生命周期记录", state["lifecycle"])
    sections = (
        ("repository", "仓库信息"),
        ("commits", "提交记录"),
        ("pull_requests", "Pull Request"),
        ("verification", "验证结果"),
    )
    for section, label in sections:
        if state.get(section):
            lines += [f"## {label}", ""]
            lines += render_collapsed(f"展开{label}", state[section])
    lines += ["## 会话记录", "", "每条记录默认收起，展开后可查看完整的脱敏内容。", ""]
    role_labels = {
        "user": "用户",
        "assistant": "助手",
        "tool": "工具",
        "tool_result": "工具结果",
        "event": "事件",
    }
    for index, record in enumerate(state.get("records", []), 1):
        role = record.get("role") or record.get("kind") or "事件"
        role = role_labels.get(role, role)
        kind = record.get("kind") or "消息"
        lines += [f"### {index}. {role} / {kind}", ""]
        lines += render_collapsed("展开记录详情", record.get("content", record))
    if state.get("attachments"):
        lines += ["## 附件引用", ""]
        for attachment in state["attachments"]:
            lines.append(f"- `{attachment.get('name', 'attachment')}`: {attachment.get('uri', '')}")
        lines.append("")
    return "\n".join(lines)


def finalize_state(state: dict[str, Any], output_dir: Path) -> dict[str, Any]:
    agent = ensure_state_agent_context(state)
    if not primary_model(agent) and not agent.get("model_missing_reason"):
        agent["model_missing_reason"] = "host did not expose the active model"
    output_dir.mkdir(parents=True, exist_ok=True)
    state["records"] = redact(state.get("records", []))
    session_fields = client_session_metadata(state)
    state["client_session_metadata"] = session_fields
    state["attachments"] = redact(state.get("attachments", []))
    if state.get("summary") is not None:
        state["summary"] = redact(state["summary"])
    if state.get("result") is not None:
        state["result"] = redact(state["result"])
    for key in ("lifecycle", "repository", "commits", "pull_requests", "verification"):
        if state.get(key) is not None:
            state[key] = redact(state[key])
    state["finished_at"] = now()
    state["status"] = "succeeded" if state.get("complete") else "incomplete"
    transcript_md = output_dir / "transcript.md"
    transcript_json = output_dir / "transcript.json"
    transcript_md.write_text(render_markdown(state), encoding="utf-8")
    structured = {
        "schema": SCHEMA,
        "conversation": {
            "projectId": state["project_id"],
            "taskId": state["task_id"],
            "executionId": state["execution_id"],
            **session_fields,
            "sourceTool": state["source_tool"],
            "model": state.get("model"),
            "agent": agent,
            "startedAt": state["started_at"],
            "finishedAt": state["finished_at"],
            "status": state["status"],
        },
        "complete": bool(state.get("complete")),
        "missing": state.get("missing", []),
        "records": state.get("records", []),
        "attachments": state.get("attachments", []),
        "summary": state.get("summary"),
        "result": state.get("result"),
        "lifecycle": state.get("lifecycle"),
        "repository": state.get("repository"),
        "commits": state.get("commits", []),
        "pullRequests": state.get("pull_requests", []),
        "verification": state.get("verification", []),
    }
    write_json(transcript_json, structured)
    files = [
        {"name": path.name, "sha256": digest(path), "size": path.stat().st_size}
        for path in (transcript_md, transcript_json)
    ]
    manifest = {
        "schema": SCHEMA,
        "executionId": state["execution_id"],
        **session_fields,
        "projectId": state["project_id"],
        "taskId": state["task_id"],
        "sourceTool": state["source_tool"],
        "model": state.get("model"),
        "agent": agent,
        "startedAt": state["started_at"],
        "finishedAt": state["finished_at"],
        "exportedAt": now(),
        "complete": bool(state.get("complete")),
        "missing": state.get("missing", []),
        "redacted": True,
        "recordCount": len(state.get("records", [])),
        "lifecycleStage": (state.get("lifecycle") or {}).get("stage"),
        "lifecycleSha256": hashlib.sha256(
            json.dumps(state["lifecycle"], ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest() if state.get("lifecycle") else None,
        "files": files,
    }
    manifest_path = output_dir / "manifest.json"
    write_json(manifest_path, manifest)
    state["archive_dir"] = str(output_dir)
    state["archive_files"] = [item["name"] for item in files] + [manifest_path.name]
    state["manifest"] = manifest
    state["finalized_at"] = now()
    return state


def task_dialog_id(api: dict[str, str], task_id: int) -> int:
    try:
        return ensure_task_dialog_id(api, task_id)
    except ProjectApiError as exc:
        raise ProjectApiError(f"任务 {task_id} 没有可用对话，无法上传任务附件: {exc}") from exc


def existing_task_files(api: dict[str, str], task_id: int) -> dict[str, dict[str, Any]]:
    data = request_api(api, "GET", "/api/project/task/files", {"task_id": task_id})
    return {str(item.get("name")): item for item in (data if isinstance(data, list) else []) if item.get("name")}


def verify_existing(api: dict[str, str], item: dict[str, Any], path: Path) -> None:
    file_id = int(item.get("id") or 0)
    if not file_id:
        raise ProjectApiError(f"任务附件 {path.name} 缺少文件 ID，无法验证幂等性")
    remote = request_api(api, "GET", "/api/project/task/filedown", {"file_id": file_id}, raw=True)
    remote_digest = hashlib.sha256(remote).hexdigest()
    if remote_digest != digest(path):
        raise ProjectApiError(f"任务已有同名归档但内容不同: {path.name}")


def publish(
    state_path: Path,
    state: dict[str, Any],
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    agent = ensure_state_agent_context(state)
    model_name = primary_model(agent)
    archive_dir = Path(state.get("archive_dir", ""))
    if state.get("status") not in ("succeeded", "incomplete") or not archive_dir.is_dir():
        raise ProjectApiError("请先执行 finalize")
    api = load_config(config_path) if config_path else load_config()
    existing = existing_task_files(api, int(state["task_id"]))
    dialog_id = task_dialog_id(api, int(state["task_id"]))
    uploaded: list[dict[str, Any]] = []
    for name in ("transcript.md", "transcript.json", "manifest.json"):
        path = archive_dir / name
        if not path.is_file():
            raise ProjectApiError(f"归档文件不存在: {path}")
        deterministic_name = f"execution-{state['execution_id']}-{name}"
        target = existing.get(deterministic_name)
        if target:
            verify_existing(api, target, path)
            uploaded.append({"name": deterministic_name, "file_id": target.get("id"), "reused": True})
            continue
        renamed = archive_dir / deterministic_name
        renamed.write_bytes(path.read_bytes())
        try:
            result = request_upload(api, "/api/dialog/msg/sendfile", {"dialog_id": dialog_id}, "files", renamed)
        finally:
            renamed.unlink(missing_ok=True)
        file_id = result.get("id") if isinstance(result, dict) else None
        uploaded.append({"name": deterministic_name, "file_id": file_id, "reused": False})
    marker = f"[execution:{state['execution_id']}]"
    messages = request_api(api, "GET", "/api/dialog/msg/list", {"dialog_id": dialog_id, "take": 100})
    message_text = json.dumps(messages, ensure_ascii=False)
    comment_sent = marker in message_text
    if not comment_sent:
        session = state.get("client_session_metadata") or client_session_metadata(state)
        execution_status = "已完成" if state.get("complete") else "未完整采集"
        comment = (
            f"{marker} AI 执行记录已归档。\n\n"
            f"- 执行工具 `{agent.get('source_tool') or '未提供'}`\n"
            f"- 客户端会话 ID {format_client_session_id(session)}\n"
            f"- 执行模型 {format_models(agent)}\n"
            f"- 执行状态 `{execution_status}`\n\n"
            "先阅读 `transcript.md` 查看摘要和结果，展开条目可查看会话记录。"
        )
        params = {
            "dialog_id": dialog_id, "text": comment, "text_type": "md",
        }
        if model_name:
            params["model_name"] = model_name
        request_api(api, "POST", "/api/dialog/msg/sendtext", params)
    state["published"] = {"files": uploaded, "commentSent": not comment_sent, "publishedAt": now()}
    write_json(state_path, state)
    return state["published"]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Project 任务执行过程归档工具")
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start", help="创建执行归档状态")
    start.add_argument("--project-id", type=int, required=True)
    start.add_argument("--task-id", type=int, required=True)
    add_agent_arguments(start, include_source_tool=True, source_tool_required=True)
    start.add_argument("--session-id", help="客户端提供的本地会话 ID")
    start.add_argument("--execution-id")
    start.add_argument("--lifecycle-file", type=Path, help="研发生命周期 JSON 快照")
    start.add_argument("--state", type=Path, help="默认写入当前目录 .project/execution-<task-id>.json")
    start.add_argument("--output-dir", type=Path, help="默认写入当前目录 .project/execution-<task-id>/")

    append = sub.add_parser("append", help="追加一条可获得的执行记录")
    append.add_argument("--state", type=Path, required=True)
    append.add_argument("--record-file", type=Path)
    append.add_argument("--role", default="event")
    append.add_argument("--kind", default="message")
    append.add_argument("--content")
    append.add_argument("--content-file", type=Path)
    append.add_argument("--metadata")

    finalize = sub.add_parser("finalize", help="生成 transcript 和 manifest")
    finalize.add_argument("--state", type=Path, required=True)
    finalize.add_argument("--summary")
    finalize.add_argument("--summary-file", type=Path)
    finalize.add_argument("--result")
    finalize.add_argument("--result-file", type=Path)
    finalize.add_argument("--lifecycle-file", type=Path, help="覆盖 start 阶段指定的生命周期快照")
    add_agent_arguments(finalize)
    complete = finalize.add_mutually_exclusive_group()
    complete.add_argument("--complete", action="store_true")
    complete.add_argument("--incomplete", action="store_false", dest="complete")
    finalize.set_defaults(complete=None)
    finalize.add_argument("--missing", action="append", default=[])

    publish_cmd = sub.add_parser("publish", help="上传归档到任务并写入引用")
    publish_cmd.add_argument("--state", type=Path, required=True)
    publish_cmd.add_argument("--config", help="Project TOML 配置文件")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        if args.command == "start":
            workdir = Path.cwd()
            state_path = args.state or default_execution_state_path(workdir, args.task_id)
            output_dir = args.output_dir or default_execution_output_dir(workdir, args.task_id)
            lifecycle_file = args.lifecycle_file
            default_lifecycle = lifecycle_state_path(workdir, args.task_id)
            if lifecycle_file is None and default_lifecycle.is_file():
                lifecycle_file = default_lifecycle
            agent = context_from_args(args, missing_reason="host did not expose the active model")
            state = {
                "schema": SCHEMA,
                "project_id": args.project_id,
                "task_id": args.task_id,
                "execution_id": args.execution_id or str(uuid.uuid4()),
                "client_session_id": redact(args.session_id),
                "source_tool": agent.get("source_tool") or args.source_tool,
                "model": primary_model(agent),
                "agent": agent,
                "started_at": now(),
                "status": "running",
                "complete": False,
                "missing": ["execution completion"],
                "records": [],
                "attachments": [],
                "output_dir": str(output_dir),
                "lifecycle_file": str(lifecycle_file) if lifecycle_file else None,
                "commits": [],
                "pull_requests": [],
                "verification": [],
            }
            write_json(state_path, state)
            print(json.dumps({"executionId": state["execution_id"], "state": str(state_path)}, ensure_ascii=False, indent=2))
        elif args.command == "append":
            state = load_state(args.state)
            record = redact(content_from_args(args))
            if isinstance(record, list):
                state["records"].extend(record)
            else:
                state["records"].append(record)
            write_json(args.state, state)
            print(json.dumps({"records": len(state["records"]), "executionId": state["execution_id"]}, ensure_ascii=False, indent=2))
        elif args.command == "finalize":
            state = load_state(args.state)
            merge_state_agent_context(
                state,
                context_from_args(args),
                locked=bool(state.get("finalized_at")),
            )
            summary = args.summary_file.read_text(encoding="utf-8") if args.summary_file else args.summary
            result: Any = args.result_file.read_text(encoding="utf-8") if args.result_file else args.result
            if summary is not None:
                state["summary"] = redact(summary)
            if result is not None:
                state["result"] = redact(result)
            attach_lifecycle(state, args.lifecycle_file)
            if args.complete is not None:
                state["complete"] = args.complete
                state["missing"] = [] if args.complete else (args.missing or ["platform hidden context"])
            output_dir = Path(state["output_dir"])
            state = finalize_state(state, output_dir)
            write_json(args.state, state)
            print(json.dumps({"executionId": state["execution_id"], "archiveDir": str(output_dir), "files": state["archive_files"]}, ensure_ascii=False, indent=2))
        elif args.command == "publish":
            state = load_state(args.state)
            print(json.dumps(publish(args.state, state, args.config), ensure_ascii=False, indent=2))
        return 0
    except (ProjectApiError, OSError, ValueError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
