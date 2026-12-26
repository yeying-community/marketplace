#!/usr/bin/env python3
"""Send one bounded maintenance run report to the configured Feishu group."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from maintenance import load_config, private_json, read_private
from maintenance_evidence import sanitize


MAX_REPORT_CHARS = 10000


def read_feishu_config(path: Path) -> dict[str, str]:
    if path.is_symlink() or not path.is_file() or stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ValueError("Feishu configuration must be a private regular file.")
    if path.stat().st_size > 65536:
        raise ValueError("Feishu configuration exceeds its size limit.")
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip("\"'")
    webhook = values.get("TESTER_FEISHU_WEBHOOK_URL", "")
    parsed = urlsplit(webhook)
    if (parsed.scheme != "https" or parsed.hostname != "open.feishu.cn"
            or not parsed.path.startswith("/open-apis/bot/v2/hook/")):
        raise ValueError("Feishu webhook address is missing or invalid.")
    return values


def bounded(value: object, limit: int = 700) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[:limit - 1] + "…"


def beijing_time(value: object) -> str:
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            try:
                parsed = datetime.strptime(value[:20], "%Y-%m-%dT%H-%M-%SZ").replace(tzinfo=timezone.utc)
                return parsed.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
            except ValueError:
                pass
    return "时间未知"


def item_lines(item: dict, index: int) -> list[str]:
    result = item.get("result") if isinstance(item.get("result"), dict) else {}
    project = bounded(item.get("project", "未指定项目"), 100)
    kind = bounded(item.get("kind", "任务"), 60)
    status = bounded(item.get("status", result.get("status", "unknown")), 80)
    classification = bounded(result.get("classification", "未分类"), 80)
    lines = [f"**{index}. {project} · {kind}**", f"执行状态：{status}，结论类型：{classification}"]
    if item.get("batch"):
        lines.append("测试批次：" + bounded(item["batch"], 60) + " / " + bounded(item.get("stage"), 50))
    if item.get("service"):
        lines.append("启动失败的服务：" + bounded(item["service"], 80))
    if item.get("reason"):
        lines.append("阻塞原因：" + bounded(item["reason"]))
    findings = result.get("coverage_findings")
    if isinstance(findings, list) and findings:
        lines.append("覆盖检查：" + "。".join(bounded(value, 250) for value in findings[:3]))
    summary = bounded(result.get("summary"), 900)
    if summary:
        lines.append("结论：" + summary)
    root_cause = bounded(result.get("root_cause"), 1200)
    if root_cause:
        lines.append("原因判断：" + root_cause)
    changes = result.get("proposed_changes", [])
    if isinstance(changes, list) and changes:
        lines.append("建议处理：" + "；".join(bounded(change, 350) for change in changes[:4]))
    verification = item.get("verification", [])
    if isinstance(verification, list):
        for check in verification[:5]:
            if isinstance(check, dict):
                lines.append("验收：" + bounded(check.get("kind"), 50) + " / "
                             + bounded(check.get("project"), 80) + " / "
                             + bounded(check.get("passed", check.get("exit_code", "未通过")), 80))
    repositories = item.get("repositories") or item.get("delivery", {}).get("repositories", {})
    if isinstance(repositories, dict):
        for repository, details in sorted(repositories.items()):
            if isinstance(details, dict):
                pr_url = details.get("pr")
                if isinstance(pr_url, str) and pr_url.startswith("https://github.com/"):
                    lines.append(f"{bounded(repository, 100)} PR：{pr_url[:500]}（已提交，等待合并）")
    pr_url = item.get("pr_url") or item.get("url")
    if isinstance(pr_url, str) and pr_url.startswith("https://github.com/"):
        lines.append("PR：" + pr_url[:500] + "（已提交，等待合并）")
    limitations = result.get("limitations", [])
    if isinstance(limitations, list) and limitations:
        lines.append("限制：" + "；".join(bounded(value, 300) for value in limitations[:3]))
    return lines


def render_report(latest: dict, exit_code: int, config: dict | None = None) -> str:
    checked_at = latest.get("checked_at") or latest.get("run")
    status = latest.get("status", "unknown")
    title = {
        "completed": "维护分析完成",
        "collected": "只读采集完成",
        "needs-attention": "维护需要跟进",
        "failed": "维护任务失败",
        "interrupted": "维护任务中断",
        "deferred": "维护任务已延期",
    }.get(status, "维护任务状态异常")
    lines = [
        "定时维护运行报告",
        "运行时间（北京时间）：" + beijing_time(checked_at),
        "状态：" + title,
        "运行编号：" + bounded(latest.get("run", "未知"), 100),
        "模型/修复模式：" + bounded(latest.get("mode", "未知"), 100),
    ]
    if isinstance(config, dict):
        projects = config.get("projects", {})
        covered = sum(
            any(check.get("kind") == "e2e" for check in project.get("checks", []) if isinstance(check, dict))
            for project in projects.values() if isinstance(project, dict)
        ) if isinstance(projects, dict) else 0
        total = len(projects) if isinstance(projects, dict) else 0
        delivery = config.get("delivery", {}).get("enabled", False)
        lines.append(f"真实 E2E 验收配置：{covered}/{total} 个项目，PR 发布{'已启用' if delivery else '未启用'}")
    labels = {"open": "待合并", "merged": "已合并", "closed": "已关闭",
              "head_changed": "分支有新提交，原版本合并情况待核实", "unknown": "状态未确认"}
    for pr in latest.get("pull_requests", []):
        lines.append(f"PR {labels.get(pr['status'], '状态未确认')} {pr['pr']} ({pr['head'][:8]})")
    projects = latest.get("projects") or {}
    if projects:
        lines.append("最近实际执行（通过 / 总数，启动失败的批次不计入）")
        for project, data in sorted(projects.items()):
            counts = data.get("counts")
            result = (f"{counts.get('expected', 0)}/{sum(counts.values())} · {data['executed_run']}"
                      if counts else "暂无执行记录")
            lines.append(f"{project}  {result}")
        blocked = {(value.get("run"), value.get("stage")) for value in projects.values()
                   if (value.get("stage") or "").startswith("preflight")}
        for batch, stage in sorted(blocked):
            lines.append(f"启动受阻  {batch} · {stage}")
    items = latest.get("items", [])
    if isinstance(items, list) and items:
        lines.append("")
        for index, item in enumerate(items[:5], 1):
            if isinstance(item, dict):
                lines.extend(item_lines(item, index))
                lines.append("")
    else:
        lines.extend(["", "本轮没有可执行的项目分析结果。"])
    selected = latest.get("selected", [])
    if isinstance(selected, list) and selected:
        lines.append("本轮选择：" + "、".join(
            bounded(f"{entry.get('project', '?')}/{entry.get('kind', '?')}", 100)
            for entry in selected[:8] if isinstance(entry, dict)
        ))
    if exit_code:
        lines.append("维护命令退出码：" + str(exit_code))
    reason = bounded(latest.get("reason"), 1200)
    if reason:
        lines.extend(["", "阻塞原因：" + reason])
    lines.extend([
        "",
        "发布说明：仅当候选修复通过配置的真实 E2E 验收后才会提交 PR。",
    ])
    report = "\n".join(lines)
    if len(report) > MAX_REPORT_CHARS:
        report = report[:MAX_REPORT_CHARS - 80] + "\n…完整细节保留在 GPU 私有维护记录中。"
    return sanitize(report)


def send_via_deployer(common_script: Path, feishu_file: Path, scene: str, prefix: str, text: str) -> None:
    values = read_feishu_config(feishu_file)
    if not scene or not scene.replace("_", "").isalnum():
        raise ValueError("Deployer Feishu scene is invalid.")
    scene_upper = scene.upper()
    environment = os.environ.copy()
    environment["FEISHU_NOTIFY_CONFIG_LOADED"] = "true"
    environment[f"{scene_upper}_WEBHOOK_URL"] = values["TESTER_FEISHU_WEBHOOK_URL"]
    environment[f"{scene_upper}_SECRET"] = values.get("TESTER_FEISHU_SECRET", "")
    environment[f"{scene_upper}_PREFIX"] = prefix
    command = 'source "$1"; send_feishu_message "$2" "$3"'
    try:
        result = subprocess.run(["/bin/bash", "-c", command, "yeying-tester-notify",
                                 str(common_script), scene, text], env=environment,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, timeout=60, check=False)
    except subprocess.TimeoutExpired:
        raise RuntimeError("Deployer Feishu notification timed out.") from None
    if result.returncode:
        raise RuntimeError("Deployer Feishu notification command failed.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--exit-code", type=int, default=0)
    parser.add_argument("--result-file", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        config = load_config(args.config)
        notifications = config.get("notifications", {})
        if not notifications.get("enabled"):
            print("Feishu maintenance reporting is disabled.")
            return 0
        read_feishu_config(Path(notifications["feishu_config"]))
        if args.result_file is not None:
            if args.result_file.is_symlink() or not args.result_file.is_file() or args.result_file.stat().st_mode & 0o077:
                raise ValueError("Maintenance invocation result must be a private regular file.")
            if args.result_file.stat().st_size > 1024 * 1024:
                raise ValueError("Maintenance invocation result exceeds its size limit.")
            latest = json.loads(args.result_file.read_text(encoding="utf-8"))
            if not isinstance(latest, dict):
                raise ValueError("Maintenance invocation result is invalid.")
        else:
            latest = read_private(Path(config["state_dir"]) / "latest.json")
        report = render_report(latest, args.exit_code, config)
        if args.dry_run:
            print(report)
            return 0
        send_via_deployer(Path(notifications["deployer_common"]),
                          Path(notifications["feishu_config"]),
                          notifications.get("scene", "default_notify"),
                          notifications.get("prefix", "[Tester维护]"), report)
        receipt_dir = Path(config["state_dir"]) / "notifications"
        receipt = {"run": latest.get("run"), "status": "sent", "sent_at": datetime.now(timezone.utc).isoformat()}
        safe_id = "".join(ch for ch in str(latest.get("run", "unknown")) if ch.isalnum() or ch in "-_")
        private_json(receipt_dir / f"{safe_id or 'unknown'}.json", receipt)
        print("Feishu maintenance report sent.")
        return 0
    except (OSError, ValueError, KeyError, json.JSONDecodeError, RuntimeError, subprocess.SubprocessError) as error:
        print("Feishu maintenance report failed: " + str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
