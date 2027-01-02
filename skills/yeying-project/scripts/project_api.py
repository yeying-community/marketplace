#!/usr/bin/env python3
"""Signed client for the YeYing Project automation API."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import stat
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from project_agent_context import (
    ENV_MODEL,
    add_agent_arguments,
    build_agent_context,
    context_from_args,
    primary_model,
)
from project_config import ConfigError, load as load_project_config
import project_execution_observation as execution_observation
import project_review


class ProjectApiError(RuntimeError):
    def __init__(self, message: str, *, server_rejected: bool = False):
        super().__init__(message)
        self.server_rejected = server_rejected


TERMINAL_EXECUTION_REPORT_REJECTIONS = (
    "执行身份已失效或未获授权",
    "执行状态已结束或任务已暂停",
    "任务版本已更新，请刷新后重试",
)


def normalize_comment_content(content: str) -> str:
    """Accept escaped newlines from shell and agent command invocations."""
    return content.replace("\\r\\n", "\n").replace("\\n", "\n")


def markdown_to_task_html(content: str) -> str:
    """Convert the Markdown accepted by the Skill into Task's HTML editor format."""
    content = normalize_comment_content(content).replace("\r\n", "\n").replace("\r", "\n").strip()
    if not content:
        return ""

    def inline(value: str) -> str:
        value = value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        value = re.sub(r"`([^`]+)`", r"<code>\1</code>", value)
        value = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", value)
        value = re.sub(r"\*([^*]+)\*", r"<em>\1</em>", value)
        return re.sub(
            r"\[([^\]]+)\]\((https?://[^\s)]+)\)",
            r'<a href="\2" target="_blank">\1</a>',
            value,
        )

    blocks: list[str] = []
    paragraph: list[str] = []
    list_tag = ""
    list_items: list[str] = []

    def flush_paragraph() -> None:
        nonlocal paragraph
        if paragraph:
            blocks.append(f"<p>{'<br>'.join(inline(line) for line in paragraph)}</p>")
            paragraph = []

    def flush_list() -> None:
        nonlocal list_tag, list_items
        if list_items:
            blocks.append(f"<{list_tag}>{''.join(f'<li>{inline(item)}</li>' for item in list_items)}</{list_tag}>")
            list_items = []
            list_tag = ""

    for source_line in content.split("\n"):
        line = source_line.strip()
        if not line:
            flush_paragraph()
            flush_list()
            continue
        heading = re.match(r"^(#{1,6})\s+(.+)$", line)
        unordered = re.match(r"^[-*+]\s+(.+)$", line)
        ordered = re.match(r"^\d+[.)]\s+(.+)$", line)
        if heading:
            flush_paragraph()
            flush_list()
            level = len(heading.group(1))
            blocks.append(f"<h{level}>{inline(heading.group(2))}</h{level}>")
        elif unordered or ordered:
            flush_paragraph()
            next_tag = "ul" if unordered else "ol"
            if list_items and list_tag != next_tag:
                flush_list()
            list_tag = next_tag
            list_items.append((unordered or ordered).group(1))
        else:
            flush_list()
            paragraph.append(line)
    flush_paragraph()
    flush_list()
    return "".join(blocks)


def load_config(explicit_path: str | Path | None = None) -> dict[str, str]:
    try:
        settings = load_project_config(explicit_path)
    except ConfigError as exc:
        raise ProjectApiError(str(exc)) from exc
    return {
        "url": settings.base_url,
        "access_key": settings.access_key,
        "secret_key": settings.secret_key,
        "agent_access_key": settings.agent_access_key or "",
        "agent_secret_key": settings.agent_secret_key or "",
    }


def canonical_query(params: dict[str, Any]) -> str:
    """Build canonical query string matching PHP's http_build_query(RFC3986)."""
    items: list[tuple[str, str]] = []
    for key in sorted(params):
        value = params[key]
        if isinstance(value, list):
            for i, item in enumerate(value):
                items.append((f"{key}[{i}]", str(item)))
        else:
            items.append((key, str(value)))
    return urllib.parse.urlencode(items, quote_via=urllib.parse.quote)


def request_api(
    config: dict[str, str],
    method: str,
    path: str,
    params: dict[str, Any] | None = None,
    *,
    raw: bool = False,
    profile: str = "project",
    extra_headers: dict[str, str] | None = None,
    timeout: float = 30,
) -> Any:
    if profile not in {"project", "agent"}:
        raise ProjectApiError("Project API 凭据配置类型无效")
    method = method.upper()
    params = params or {}
    query = canonical_query(params) if method == "GET" else ""
    body = b"" if method == "GET" else json.dumps(
        params, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    timestamp = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    nonce = secrets.token_hex(16)
    canonical = "\n".join(
        [method, path, query, hashlib.sha256(body).hexdigest(), timestamp, nonce]
    )
    access_key = config.get("agent_access_key", "") if profile == "agent" else config.get("access_key", "")
    secret_key = config.get("agent_secret_key", "") if profile == "agent" else config.get("secret_key", "")
    if not access_key or not secret_key:
        if profile == "agent":
            raise ProjectApiError("缺少 Agent 执行令牌配置，请设置 [agent].access_key 和 [agent].secret_key")
        raise ProjectApiError("缺少 Project 令牌配置，请设置 [project].access_key 和 [project].secret_key")
    derived_key = hashlib.sha256(secret_key.encode("utf-8")).hexdigest().encode("ascii")
    signature = hmac.new(derived_key, canonical.encode("utf-8"), hashlib.sha256).hexdigest()
    url = f"{config['url']}{path}"
    if query:
        url = f"{url}?{query}"
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "X-YY-AK": access_key,
        "X-YY-Timestamp": timestamp,
        "X-YY-Nonce": nonce,
        "X-YY-Signature": signature,
        "User-Agent": "yeying-project/1.0",
    }
    reserved_headers = {"accept", "content-type", "x-yy-ak", "x-yy-timestamp", "x-yy-nonce", "x-yy-signature"}
    if any(name.lower() in reserved_headers for name in (extra_headers or {})):
        raise ProjectApiError("额外请求头不能覆盖签名或认证字段")
    headers.update(extra_headers or {})
    request = urllib.request.Request(url, data=body if method != "GET" else None, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            content = response.read()
            if raw:
                return content
            payload = json.loads(content.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise ProjectApiError(f"HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, UnicodeError, json.JSONDecodeError) as exc:
        raise ProjectApiError(f"请求 Project 失败: {exc}") from exc

    if not isinstance(payload, dict) or type(payload.get("ret")) is not int:
        raise ProjectApiError("Project API 返回的响应信封格式无效")
    if payload["ret"] != 1:
        raise ProjectApiError(
            str(payload.get("msg") or "Project API 返回失败"),
            server_rejected=payload.get("ret") == 0,
        )
    return payload.get("data")


def ensure_task_dialog_id(config: dict[str, str], task_id: int) -> int:
    """Create or reuse the task discussion and return its dialog ID."""
    data = request_api(config, "GET", "/api/project/task/dialog", {"task_id": task_id})
    dialog_id = int(data.get("dialog_id") or 0) if isinstance(data, dict) else 0
    if dialog_id <= 0:
        raise ProjectApiError(f"任务 {task_id} 的对话创建失败")
    return dialog_id



def build_multipart(file_field: str, file_path: Path) -> tuple[bytes, str]:
    """Build a multipart/form-data body containing only the file field."""
    boundary = "----yeying-skill-boundary-" + secrets.token_hex(16)
    file_data = file_path.read_bytes()
    filename = file_path.name
    body = (
        f"--{boundary}\r\n".encode()
        + (
            f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode()
        + file_data
        + f"\r\n--{boundary}--\r\n".encode()
    )
    return body, f"multipart/form-data; boundary={boundary}"


def request_upload(
    config: dict[str, str],
    path: str,
    params: dict[str, Any],
    file_field: str,
    file_path: Path,
) -> Any:
    """Upload a file via multipart/form-data with AK/SK signing.

    Query parameters (pid, cover, etc.) go into the URL so the server's
    signature verification can see them. Only the file binary goes in the body.
    """
    body, content_type = build_multipart(file_field, file_path)
    timestamp = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    nonce = secrets.token_hex(16)
    query = canonical_query(params)
    # Swoole parses multipart before getContent() runs, so the server sees an empty
    # body. Sign with the empty-string hash to match the server-side canonical.
    canonical = "\n".join(
        ["POST", path, query, hashlib.sha256(b"").hexdigest(), timestamp, nonce]
    )
    derived_key = hashlib.sha256(config["secret_key"].encode("utf-8")).hexdigest().encode("ascii")
    signature = hmac.new(derived_key, canonical.encode("utf-8"), hashlib.sha256).hexdigest()
    url = f"{config['url']}{path}"
    if query:
        url = f"{url}?{query}"
    headers = {
        "Accept": "application/json",
        "Content-Type": content_type,
        "X-YY-AK": config["access_key"],
        "X-YY-Timestamp": timestamp,
        "X-YY-Nonce": nonce,
        "X-YY-Signature": signature,
        "User-Agent": "yeying-project/1.0",
    }
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            content = response.read()
            payload = json.loads(content.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise ProjectApiError(f"HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise ProjectApiError(f"上传文件失败: {exc}") from exc
    if payload.get("ret") != 1:
        raise ProjectApiError(str(payload.get("msg") or "Project API 返回失败"))
    return payload.get("data")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="YeYing Project 自动化协作客户端")
    parser.add_argument("--config", help="TOML 配置文件，默认 ~/.yeying/skills/project/config.toml")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("projects", help="列出令牌可访问项目")

    tasks = subparsers.add_parser("tasks", help="列出项目任务")
    tasks.add_argument("--project-id", type=int, required=True)
    tasks.add_argument("--keyword")
    tasks.add_argument("--page", type=int, default=1)
    tasks.add_argument("--pagesize", type=int, default=50)

    task_create = subparsers.add_parser("task-create", help="创建项目任务")
    task_create.add_argument("--project-id", type=int, required=True)
    task_create.add_argument("--name", required=True)
    task_create.add_argument("--column-id", help="列表 ID 或名称；留空使用项目第一个列表")
    task_create_content = task_create.add_mutually_exclusive_group()
    task_create_content.add_argument("--content", help="Markdown 格式的任务详情")
    task_create_content.add_argument("--content-file", type=Path, help="包含任务详情的 UTF-8 文件")
    task_create.add_argument("--content-format", choices=("markdown", "html"), default="markdown")
    task_create_owner = task_create.add_mutually_exclusive_group()
    task_create_owner.add_argument("--owner", type=int, help="负责人用户 ID；留空时由服务端使用当前 AK/SK 所属用户")
    task_create_owner.add_argument("--unassigned", action="store_true", help="显式创建未领取任务")
    task_create.add_argument("--times", help="JSON 数组或对象")
    task_create.add_argument("--subtasks", help="JSON 子任务数组")
    task_create.add_argument("--top", action="store_true", help="将任务排到列表最前面")

    task = subparsers.add_parser("task", help="读取任务详情和最近讨论")
    task.add_argument("--task-id", type=int, required=True)

    comment = subparsers.add_parser("comment", help="追加任务评论")
    comment.add_argument("--task-id", type=int, required=True)
    comment.add_argument("--update-id", type=int, help="编辑当前用户发送的指定消息")
    comment.add_argument("--model", help=f"当前主模型 ID；也可使用 {ENV_MODEL}")
    content = comment.add_mutually_exclusive_group(required=True)
    content.add_argument("--content")
    content.add_argument("--content-file", type=Path)

    update = subparsers.add_parser("update", help="更新任务普通字段")
    update.add_argument("--task-id", type=int, required=True)
    update.add_argument("--name")
    update_content = update.add_mutually_exclusive_group()
    update_content.add_argument("--content", help="Markdown 格式的任务详情")
    update_content.add_argument("--content-file", type=Path, help="包含 Markdown 任务详情的 UTF-8 文件")
    update.add_argument("--content-format", choices=("markdown", "html"), default="markdown")
    update.add_argument("--color")
    update.add_argument("--task-tag", help="JSON 数组")
    update.add_argument("--priority-level", type=int, dest="p_level")
    update.add_argument("--priority-name", dest="p_name")
    update.add_argument("--priority-color", dest="p_color")
    update.add_argument("--times", help="JSON 对象或数组")

    status = subparsers.add_parser("status", help="更新任务状态")
    status.add_argument("--task-id", type=int, required=True)
    status.add_argument("--flow-item-id", type=int)
    completed = status.add_mutually_exclusive_group()
    completed.add_argument("--completed", action="store_true", dest="completed")
    completed.add_argument("--not-completed", action="store_false", dest="completed")
    status.set_defaults(completed=None)

    project_review.add_commands(subparsers)

    execution_one = subparsers.add_parser("execution-one", help="以 Agent 执行令牌读取任务与执行上下文")
    execution_one.add_argument("--task-id", type=int, required=True)

    execution_request = subparsers.add_parser("execution-request", help="为任务建立限时 Agent 执行请求")
    execution_request.add_argument("--task-id", type=int, required=True)
    execution_request.add_argument("--revision", type=int, required=True)

    execution_plan = subparsers.add_parser("execution-plan", help="提交任务执行约定，扩大预算仍需实际用户")
    execution_plan.add_argument("--task-id", type=int, required=True)
    execution_plan.add_argument("--revision", type=int, required=True)
    execution_plan.add_argument("--proposal-file", type=Path, required=True)

    execution_claim = subparsers.add_parser("execution-claim", help="以受限 Agent 令牌领取执行请求")
    execution_claim.add_argument("--task-id", type=int, required=True)
    execution_claim.add_argument("--run-id", type=int, required=True)
    execution_claim.add_argument("--state", type=Path, help="运行密钥状态文件，默认 .project/run-<run-id>.json")
    execution_claim.add_argument("--session-id", help="客户端公开的原生会话 ID")
    execution_claim.add_argument("--archive-url", help="已发布的脱敏执行归档链接")
    execution_claim.add_argument("--supervised", action="store_true", help="声明使用截止时间与停止回执监督器")
    execution_claim.add_argument("--usage-metric", action="append", choices=execution_observation.METRICS, default=[], help="宿主能够读取的累计用量指标，可重复")
    add_agent_arguments(execution_claim, include_source_tool=True, source_tool_required=True)

    execution_report = subparsers.add_parser("execution-report", help="回报 Agent 运行状态")
    execution_report.add_argument("--task-id", type=int, required=True)
    execution_report.add_argument("--run-id", type=int, required=True)
    execution_report.add_argument("--status", choices=("running", "waiting", "succeeded", "failed"), required=True)
    execution_report.add_argument("--summary", required=True)
    execution_report.add_argument("--state", type=Path, help="默认使用 .project/run-<run-id>.json")

    execution_observe = subparsers.add_parser("execution-observe", help="上传累计用量与停止回执，或重试本地待发送内容")
    execution_observe.add_argument("--task-id", type=int, required=True)
    execution_observe.add_argument("--run-id", type=int, required=True)
    execution_observe.add_argument("--state", type=Path)
    execution_observe.add_argument("--usage-file", type=Path, help="绑定当前任务与运行的私有累计用量 JSON")
    execution_observe.add_argument("--stop-file", type=Path, help="只包含停止回执字段的私有 JSON")
    execution_observe.add_argument("--retry", action="store_true", help="只重发原有待发送内容")

    execution_target = subparsers.add_parser("execution-target", help="关联任务的目标提交和 PR")
    execution_target.add_argument("--task-id", type=int, required=True)
    execution_target.add_argument("--revision", type=int, required=True)
    execution_target.add_argument("--head-sha", required=True)
    execution_target.add_argument("--pull-number", type=int, required=True)
    execution_target.add_argument("--reported-run-id", type=int, help="关联成功报告时传入该报告的运行编号")

    execution_sync = subparsers.add_parser("execution-sync", help="请求重新核验任务的 GitHub 证据")
    execution_sync.add_argument("--task-id", type=int, required=True)
    execution_sync.add_argument("--revision", type=int, help="使用当前审核摘要的修订号，防止重查已变更的目标")

    file_info = subparsers.add_parser("file-info", help="获取文件下载信息")
    file_info.add_argument("--file-id", type=int, required=True)

    download = subparsers.add_parser("download", help="下载文件")
    download.add_argument("--file-id", type=int, required=True)
    download.add_argument("--output", type=Path, required=True)

    # --- 文件柜管理 ---

    file_lists = subparsers.add_parser("file-lists", help="列出文件柜目录")
    file_lists.add_argument("--pid", type=int, default=0, help="父级文件夹ID，默认为根目录")

    file_one = subparsers.add_parser("file-one", help="获取文件元信息")
    file_one.add_argument("--id", type=int, required=True)
    file_one.add_argument("--with-url", choices=("yes", "no"), default="no")
    file_one.add_argument("--with-text", choices=("yes", "no"), default="no")
    file_one.add_argument("--text-offset", type=int, default=0)
    file_one.add_argument("--text-limit", type=int, default=50000)

    file_add = subparsers.add_parser("file-add", help="创建文件夹或文档")
    file_add.add_argument("--name", required=True)
    file_add.add_argument("--type", required=True, choices=("folder", "document", "mind", "drawio", "word", "excel", "ppt"))
    file_add.add_argument("--pid", type=int, default=0)
    file_add.add_argument("--id", type=int, help="重命名已有文件")

    file_save = subparsers.add_parser("file-save", help="保存文档内容（Markdown/文本）")
    file_save.add_argument("--id", type=int, required=True)
    file_save_content = file_save.add_mutually_exclusive_group(required=True)
    file_save_content.add_argument("--content")
    file_save_content.add_argument("--content-file", type=Path)

    file_read = subparsers.add_parser("file-read", help="读取文档内容（返回纯文本）")
    file_read.add_argument("--id", type=int, required=True)

    file_upload = subparsers.add_parser("file-upload", help="上传本地文件到文件柜")
    file_upload.add_argument("--pid", type=int, default=0, help="目标父文件夹ID")
    file_upload.add_argument("--file", type=Path, required=True, help="本地文件路径")
    file_upload.add_argument("--cover", type=int, choices=(0, 1), default=0, help="是否覆盖同名文件")

    file_search = subparsers.add_parser("file-search", help="搜索文件")
    file_search.add_argument("--key")
    file_search.add_argument("--take", type=int, default=50)

    file_link = subparsers.add_parser("file-link", help="生成或获取文件分享链接")
    file_link.add_argument("--id", type=int, required=True)
    file_link.add_argument("--refresh", choices=("yes", "no"), default="no")
    file_link.add_argument("--guest-access", choices=("yes", "no"), default="no")

    file_remove = subparsers.add_parser("file-remove", help="删除文件或文件夹")
    file_remove.add_argument("--ids", nargs="+", type=int, required=True)

    file_move = subparsers.add_parser("file-move", help="移动文件或文件夹")
    file_move.add_argument("--ids", nargs="+", type=int, required=True)
    file_move.add_argument("--pid", type=int, required=True, help="目标父文件夹ID")

    return parser


def execution_state_path(run_id: int, explicit: Path | None = None) -> Path:
    return explicit or (Path.cwd() / ".project" / f"run-{run_id}.json")


def validate_execution_binding(state: dict[str, Any], task_id: int, run_id: int) -> None:
    if (type(state.get("task_id")) is not int or state["task_id"] != task_id
            or type(state.get("run_id")) is not int or state["run_id"] != run_id):
        raise ProjectApiError("运行状态文件与指定任务或运行 ID 不匹配")


def validate_claim_response(result: Any, task_id: int, run_id: int) -> None:
    if not isinstance(result, dict) or not isinstance(result.get("run"), dict):
        raise ProjectApiError("Project 未返回有效的运行数据")
    run = result["run"]
    if (type(run.get("id")) is not int or run["id"] != run_id
            or ("task_id" in run and (type(run["task_id"]) is not int or run["task_id"] != task_id))):
        raise ProjectApiError("Project 领取响应与指定任务或运行 ID 不匹配")
    for field in ("run_secret", "observation_secret"):
        if (field == "run_secret" or field in result) and (
                not isinstance(result.get(field), str) or not 1 <= len(result[field]) <= 256):
            raise ProjectApiError("Project 未返回有效的运行密钥或观察凭据")
    capabilities = run.get("capabilities", {})
    if not isinstance(capabilities, dict) or not isinstance(capabilities.get("budget", {}), dict):
        raise ProjectApiError("Project 返回的运行能力格式无效")
    if "observation_sequence" in run and (type(run["observation_sequence"]) is not int
            or not 0 <= run["observation_sequence"] <= 4_294_967_295):
        raise ProjectApiError("Project 返回的观察序号格式无效")
    if capabilities.get("budget", {}).get("enabled") and not result.get("observation_secret"):
        raise ProjectApiError("启用预算的运行没有返回观察凭据，拒绝无监督执行")


def write_execution_state(path: Path, state: dict[str, Any]) -> None:
    if path.is_symlink():
        raise ProjectApiError("运行密钥状态文件不能是符号链接")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as temporary:
            temporary_path = Path(temporary.name)
            os.chmod(temporary_path, 0o600)
            json.dump(state, temporary, ensure_ascii=False, indent=2)
            temporary.write("\n")
        os.replace(temporary_path, path)
        os.chmod(path, 0o600)
    finally:
        if temporary_path and temporary_path.exists():
            temporary_path.unlink()


def read_execution_state(path: Path) -> dict[str, Any]:
    if path.is_symlink():
        raise ProjectApiError("运行密钥状态文件不能是符号链接")
    try:
        if stat.S_IMODE(path.stat().st_mode) & 0o077:
            raise ProjectApiError("运行密钥状态文件必须限制为当前用户读取")
        state = json.loads(path.read_text(encoding="utf-8"))
    except ProjectApiError:
        raise
    except (OSError, json.JSONDecodeError) as exc:
        raise ProjectApiError(f"无法读取运行状态文件 {path}: {exc}") from exc
    if not isinstance(state, dict):
        raise ProjectApiError("运行状态文件格式无效")
    return state


def acquire_execution_lock(state_path: Path) -> int:
    import fcntl

    lock_path = state_path.with_name(state_path.name + ".supervisor.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if lock_path.is_symlink():
        raise ProjectApiError("执行状态锁文件不能是符号链接")
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid():
            raise ProjectApiError("执行状态锁必须是属于当前用户的普通文件")
        os.fchmod(descriptor, 0o600)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        os.close(descriptor)
        raise ProjectApiError("该运行已有监督器或状态写入命令在工作，请在结束后重试") from exc
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def main() -> int:
    args = build_parser().parse_args()
    state: dict[str, Any] = {}
    lock_descriptor = None
    try:
        config = load_config(args.config)
        if args.command in {"execution-claim", "execution-report", "execution-observe"}:
            lock_descriptor = acquire_execution_lock(execution_state_path(args.run_id, args.state))
        if args.command == "projects":
            data = request_api(config, "GET", "/api/project/lists", {"getstatistics": "no"})
        elif args.command == "tasks":
            params = {"project_id": args.project_id, "page": args.page, "pagesize": args.pagesize}
            if args.keyword:
                params["name"] = args.keyword
            data = request_api(config, "GET", "/api/project/task/lists", params)
        elif args.command == "task-create":
            params: dict[str, Any] = {"project_id": args.project_id, "name": args.name}
            if args.column_id:
                params["column_id"] = args.column_id
            content = args.content
            if args.content_file:
                content = args.content_file.read_text(encoding="utf-8")
            if content is not None:
                params["content"] = content if args.content_format == "html" else markdown_to_task_html(content)
            if args.unassigned:
                params["owner"] = []
            elif args.owner is not None:
                params["owner"] = args.owner
            if args.top:
                params["top"] = 1
            for key in ("times", "subtasks"):
                value = getattr(args, key)
                if value is not None:
                    try:
                        params[key] = json.loads(value)
                    except json.JSONDecodeError as exc:
                        raise ProjectApiError(f"--{key} 必须是有效 JSON") from exc
            data = request_api(config, "POST", "/api/project/task/add", params)
        elif args.command == "task":
            task = request_api(config, "GET", "/api/project/task/one", {"task_id": args.task_id})
            content = request_api(config, "GET", "/api/project/task/content", {"task_id": args.task_id})
            flows = request_api(config, "GET", "/api/project/task/flow", {"task_id": args.task_id})
            files = request_api(config, "GET", "/api/project/task/files", {"task_id": args.task_id})
            data = {"task": task, "content": content, "flows": flows, "files": files}
            dialog_id = int(task.get("dialog_id") or 0)
            if dialog_id:
                data["messages"] = request_api(config, "GET", "/api/dialog/msg/list", {
                    "dialog_id": dialog_id, "take": 50,
                })
        elif args.command == "comment":
            text = args.content
            if args.content_file:
                text = args.content_file.read_text(encoding="utf-8")
            text = normalize_comment_content(text)
            dialog_id = ensure_task_dialog_id(config, args.task_id)
            params = {
                "dialog_id": dialog_id, "text": text, "text_type": "md",
            }
            if args.update_id:
                params["update_id"] = args.update_id
            model_name = primary_model(build_agent_context(model=args.model))
            if model_name:
                params["model_name"] = model_name
            data = request_api(config, "POST", "/api/dialog/msg/sendtext", params)
        elif args.command == "update":
            params = {"task_id": args.task_id}
            for key in ("name", "color", "p_level", "p_name", "p_color"):
                value = getattr(args, key)
                if value is not None:
                    params[key] = value
            content = args.content
            if args.content_file:
                content = args.content_file.read_text(encoding="utf-8")
            if content is not None:
                params["content"] = content if args.content_format == "html" else markdown_to_task_html(content)
            for key in ("task_tag", "times"):
                value = getattr(args, key)
                if value is not None:
                    try:
                        params[key] = json.loads(value)
                    except json.JSONDecodeError as exc:
                        raise ProjectApiError(f"--{key.replace('_', '-')} 必须是有效 JSON") from exc
            if len(params) == 1:
                raise ProjectApiError("update 至少需要一个待更新字段")
            data = request_api(config, "POST", "/api/project/task/update", params)
        elif args.command == "status":
            params = {"task_id": args.task_id}
            if args.flow_item_id is not None:
                params["flow_item_id"] = args.flow_item_id
            if args.completed is not None:
                params["complete_at"] = dt.datetime.now().strftime("%Y-%m-%d %H:%M") if args.completed else False
            if len(params) == 1:
                raise ProjectApiError("status 需要 --flow-item-id、--completed 或 --not-completed")
            data = request_api(config, "POST", "/api/project/task/update", params)
        elif args.command == "execution-inbox":
            response = request_api(config, "GET", "/api/project/execution/workbench", {
                "project_id": project_review.positive(args.project_id), "filter": args.filter,
                "page": project_review.positive(args.page),
            })
            data = project_review.inbox_view(response, args.project_id, args.filter)
        elif args.command == "execution-daily":
            project_id = project_review.positive(args.project_id)
            response = request_api(config, "GET", "/api/project/execution/workbench", {
                "project_id": project_id, "view": "daily",
            }, profile="project")
            data = project_review.daily_view(response, project_id)
        elif args.command == "execution-waits":
            project_id = project_review.positive(args.project_id)
            response = request_api(config, "GET", "/api/project/execution/workbench", {
                "project_id": project_id, "view": "solution_waits",
            }, profile="project")
            data = project_review.waits_view(response, project_id)
        elif args.command == "execution-review":
            response = request_api(config, "GET", "/api/project/execution/one", {
                "task_id": project_review.positive(args.task_id), "view": "review",
            }, profile=args.profile)
            data = project_review.review_view(response, args.task_id)
        elif args.command == "execution-history":
            task_id = project_review.positive(args.task_id)
            response = request_api(config, "GET", "/api/project/gates/history", {"task_id": task_id},
                                   profile="project")
            data = project_review.history_view(response, task_id)
        elif args.command == "execution-follow-up":
            payload = project_review.follow_up_request(args)
            response = request_api(config, "POST", "/api/project/execution/followup", payload)
            data = project_review.follow_up_result(response, payload)
        elif args.command == "execution-one":
            task = request_api(config, "GET", "/api/project/task/one", {"task_id": args.task_id}, profile="agent")
            content = request_api(config, "GET", "/api/project/task/content", {"task_id": args.task_id}, profile="agent")
            flow = request_api(config, "GET", "/api/project/task/flow", {"task_id": args.task_id}, profile="agent")
            files = request_api(config, "GET", "/api/project/task/files", {"task_id": args.task_id}, profile="agent")
            execution = request_api(config, "GET", "/api/project/execution/one", {"task_id": args.task_id}, profile="agent")
            messages = []
            dialog_id = int(task.get("dialog_id") or 0) if isinstance(task, dict) else 0
            if dialog_id > 0:
                messages = request_api(config, "GET", "/api/dialog/msg/list", {
                    "dialog_id": dialog_id, "task_id": args.task_id, "take": 50,
                }, profile="agent")
            data = {"task": task, "content": content, "flow": flow, "files": files,
                    "messages": messages, "execution": execution}
        elif args.command == "execution-request":
            data = request_api(config, "POST", "/api/project/execution/request", {
                "task_id": args.task_id, "revision": args.revision,
            })
        elif args.command == "execution-plan":
            try:
                proposal = json.loads(args.proposal_file.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise ProjectApiError("执行约定文件必须是有效的 UTF-8 JSON 对象") from exc
            if not isinstance(proposal, dict):
                raise ProjectApiError("执行约定文件必须是 JSON 对象")
            data = request_api(config, "POST", "/api/project/execution/plan", {
                "task_id": args.task_id, "revision": args.revision, "proposal": proposal,
            })
        elif args.command == "execution-claim":
            state_path = execution_state_path(args.run_id, args.state)
            if args.usage_metric and not args.supervised:
                raise ProjectApiError("声明用量能力时必须同时指定 --supervised")
            requested_control = {"version": 1, "deadline": True, "stop_receipts": True,
                                 "usage_metrics": sorted(set(args.usage_metric))} if args.supervised else {}
            if state_path.is_symlink():
                raise ProjectApiError("运行密钥状态文件不能是符号链接")
            if state_path.exists():
                state = read_execution_state(state_path)
                validate_execution_binding(state, args.task_id, args.run_id)
                claim_id = state.get("claim_request_id")
                identity = state.get("identity")
                control = state.get("control", {})
                if not isinstance(claim_id, str) or not claim_id or not isinstance(identity, dict):
                    raise ProjectApiError("运行状态文件缺少领取恢复信息，不能安全重试")
                if args.supervised and requested_control != control:
                    if state.get("claim_rejected") is not True or state.get("run_secret"):
                        raise ProjectApiError("领取结果尚未明确或已经成功，不能修改原控制能力，请使用原参数恢复")
                    control = state["control"] = requested_control
                if state.pop("claim_rejected", False):
                    # Persist corrected capabilities and clear the rejection before
                    # another request can have an uncertain outcome.
                    write_execution_state(state_path, state)
            else:
                context = context_from_args(args, missing_reason="执行客户端未提供可核实的模型标识")
                identity = {
                    "client": context.get("source_tool") or "unknown",
                    "model": primary_model(context),
                    "session_id": args.session_id,
                    "archive_url": args.archive_url,
                    "model_missing_reason": context.get("model_missing_reason"),
                }
                identity = {key: value for key, value in identity.items() if value is not None}
                claim_id = uuid.uuid4().hex
                control = requested_control
                state = {
                    "task_id": args.task_id,
                    "run_id": args.run_id,
                    "claim_request_id": claim_id,
                    "identity": identity,
                    "control": control,
                    "claim_started_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                }
                # Persist the idempotency key before the server claims the run.
                write_execution_state(state_path, state)
            try:
                result = request_api(config, "POST", "/api/project/execution/claim", {
                    "task_id": args.task_id, "run_id": args.run_id, "identity": identity, "claim_id": claim_id,
                    "control": control,
                }, profile="agent")
            except ProjectApiError as exc:
                if exc.server_rejected and not state.get("run_secret"):
                    state["claim_rejected"] = True
                    write_execution_state(state_path, state)
                raise
            validate_claim_response(result, args.task_id, args.run_id)
            state["run_secret"] = result["run_secret"]
            if result.get("observation_secret"):
                state["observation_secret"] = result["observation_secret"]
                state["observation_expires_at"] = result.get("observation_expires_at")
                state.setdefault("observation_sequence", result["run"].get("observation_sequence", 0))
            state["run"] = result["run"]
            state["claimed_at"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
            write_execution_state(state_path, state)
            data = {"run": result["run"], "state_file": str(state_path), "secret_saved": True,
                    "observation_secret_saved": bool(state.get("observation_secret"))}
        elif args.command == "execution-observe":
            state_path = execution_state_path(args.run_id, args.state)
            state = read_execution_state(state_path)
            validate_execution_binding(state, args.task_id, args.run_id)
            if args.retry and (args.usage_file or args.stop_file):
                raise ProjectApiError("--retry 只能重发已持久化内容，不能附带新的用量或停止回执")
            if not args.retry:
                if not args.usage_file and not args.stop_file:
                    raise ProjectApiError("需要 --usage-file、--stop-file 或 --retry")
                monitor = execution_observation.UsageMonitor(args.usage_file, args.task_id, args.run_id,
                    timeout=30, previous=state.get("observation_local_usage"))
                usage = monitor.sample()
                if monitor.final and usage is not None:
                    usage = {metric: usage.get(metric) for metric in execution_observation.METRICS}
                stop = execution_observation.read_private_json(args.stop_file)[0] if args.stop_file else None
                execution_observation.queue_observation(state_path, state, usage=usage, stop=stop, usage_final=monitor.final)
            results = execution_observation.flush_observations(config, state_path, state)
            data = {"run_id": args.run_id, "observation_sequence": state.get("observation_sequence", 0),
                    "pending": len(state.get("observation_outbox") or []), "uploaded": len(results)}
        elif args.command == "execution-report":
            state_path = execution_state_path(args.run_id, args.state)
            state = read_execution_state(state_path)
            validate_execution_binding(state, args.task_id, args.run_id)
            secret = state.get("run_secret")
            if not isinstance(secret, str) or not secret:
                raise ProjectApiError("运行密钥已清除，不能继续回报")
            pending_report = state.get("pending_report")
            if (isinstance(pending_report, dict)
                    and pending_report.get("status") == args.status
                    and pending_report.get("summary") == args.summary
                    and isinstance(pending_report.get("event_key"), str)):
                event_key = pending_report["event_key"]
            else:
                event_key = f"skill:{args.run_id}:{uuid.uuid4().hex}"
                state["pending_report"] = {
                    "status": args.status,
                    "summary": args.summary,
                    "event_key": event_key,
                }
                write_execution_state(state_path, state)
            try:
                data = request_api(config, "POST", "/api/project/execution/report", {
                    "task_id": args.task_id, "run_id": args.run_id, "status": args.status,
                    "summary": args.summary, "event_key": event_key,
                }, profile="agent", extra_headers={"X-YY-Run-Secret": secret})
            except ProjectApiError as exc:
                if exc.server_rejected:
                    # A rejected event key cannot recover a report. A run key
                    # remains useful for correcting non-terminal report errors.
                    rejection_message = str(exc)
                    rejection_message = execution_observation.redact(rejection_message, state)
                    exc.args = (rejection_message,)
                    state.pop("pending_report", None)
                    terminal_rejection = any(
                        reason in rejection_message for reason in TERMINAL_EXECUTION_REPORT_REJECTIONS
                    )
                    if terminal_rejection:
                        state["run_secret"] = None
                    state["last_report_rejection"] = {
                        "message": rejection_message,
                        "terminal": terminal_rejection,
                        "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                    }
                    write_execution_state(state_path, state)
                raise
            state["last_report"] = {"status": args.status, "summary": args.summary}
            state.pop("pending_report", None)
            state.pop("last_report_rejection", None)
            if args.status in {"succeeded", "failed"}:
                state["run_secret"] = None
                state["completed_at"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
            write_execution_state(state_path, state)
        elif args.command == "execution-target":
            params = {
                "task_id": args.task_id, "revision": args.revision,
                "head_sha": args.head_sha, "pull_number": args.pull_number,
            }
            if args.reported_run_id is not None:
                params["reported_run_id"] = args.reported_run_id
            data = request_api(config, "POST", "/api/project/execution/target", params)
        elif args.command == "execution-sync":
            params = {"task_id": project_review.positive(args.task_id)}
            if args.revision is not None:
                params["revision"] = project_review.positive(args.revision)
            data = request_api(config, "POST", "/api/project/execution/sync", params)
        elif args.command == "file-info":
            data = request_api(config, "GET", "/api/project/task/filedetail", {"file_id": args.file_id})
        elif args.command == "download":
            data = request_api(
                config, "GET", "/api/project/task/filedown", {"file_id": args.file_id}, raw=True
            )
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_bytes(data)
            data = {"file_id": args.file_id, "output": str(args.output), "size": len(data)}
        elif args.command == "file-lists":
            data = request_api(config, "GET", "/api/file/lists", {"pid": args.pid})
        elif args.command == "file-one":
            params = {"id": args.id, "with_url": args.with_url, "with_text": args.with_text}
            if args.with_text == "yes":
                params["text_offset"] = args.text_offset
                params["text_limit"] = args.text_limit
            data = request_api(config, "GET", "/api/file/one", params)
        elif args.command == "file-add":
            params = {"name": args.name, "type": args.type, "pid": args.pid}
            if args.id:
                params["id"] = args.id
            data = request_api(config, "GET", "/api/file/add", params)
        elif args.command == "file-save":
            text = args.content
            if args.content_file:
                text = args.content_file.read_text(encoding="utf-8")
            content_payload = json.dumps({"type": "md", "content": text}, ensure_ascii=False)
            data = request_api(config, "POST", "/api/file/content/save", {"id": args.id, "content": content_payload})
        elif args.command == "file-read":
            data = request_api(config, "GET", "/api/file/content", {"id": args.id, "down": "no"})
        elif args.command == "file-upload":
            fields = {"pid": str(args.pid), "cover": str(args.cover)}
            data = request_upload(config, "/api/file/content/upload", fields, "files", args.file)
        elif args.command == "file-search":
            params = {"take": args.take}
            if args.key:
                params["key"] = args.key
            data = request_api(config, "GET", "/api/file/search", params)
        elif args.command == "file-link":
            data = request_api(config, "GET", "/api/file/link", {
                "id": args.id, "refresh": args.refresh, "guest_access": args.guest_access,
            })
        elif args.command == "file-remove":
            data = request_api(config, "GET", "/api/file/remove", {"ids": args.ids})
        elif args.command == "file-move":
            data = request_api(config, "GET", "/api/file/move", {"ids": args.ids, "pid": args.pid})
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    except (ProjectApiError, project_review.ReviewError, execution_observation.ObservationError, OSError) as exc:
        print(f"错误 {execution_observation.redact(exc, state)}", file=sys.stderr)
        return 1
    finally:
        if lock_descriptor is not None:
            os.close(lock_descriptor)


if __name__ == "__main__":
    raise SystemExit(main())
