"""Optional, bounded notification for the completed scheduled invocation."""

from __future__ import annotations

from collections import Counter
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

import analyze_errors


def settings(config: dict[str, Any]) -> tuple[Path, str] | None:
    values = config.get("notifications", {})
    if not isinstance(values, dict):
        raise ValueError("notifications must be an object")
    override = os.environ.get("YEYING_DEPLOYER_NOTIFY_SCRIPT") or os.environ.get("YEYING_OPS_NOTIFY_SCRIPT")
    enabled = values.get("enabled", bool(override))
    if not isinstance(enabled, bool):
        raise ValueError("notifications.enabled must be a boolean")
    if not enabled:
        return None
    script = override or values.get("script")
    scenario = (os.environ.get("YEYING_DEPLOYER_NOTIFY_SCENARIO") or os.environ.get("YEYING_OPS_NOTIFY_SCENARIO")
                or values.get("scenario", "monitor_service"))
    if not isinstance(script, str) or not script.strip():
        raise ValueError("notifications.script must point to the approved notification client")
    if not isinstance(scenario, str) or not scenario.strip() or scenario.startswith("-"):
        raise ValueError("invalid notifications.scenario")
    path = Path(script).expanduser()
    if not path.is_absolute():
        path = Path(config["__config_dir"]) / path
    if not path.is_file() or not os.access(path, os.R_OK):
        raise ValueError("notification script is missing or unreadable")
    return path.resolve(), scenario


def message(rows: list[dict[str, Any]], output: dict[str, Any]) -> str:
    counts = Counter(row["status"] for row in rows)
    successes = [row for row in rows if row["status"] == "success"]
    categories = Counter(row["category"] for row in successes)
    sources = output["analysis"]["sources"]
    missing = [name for name, status in sources.items() if status != "ready"]
    total = sum(row["occurrences"] for row in rows)
    skipped = sum(row["occurrences"] for row in rows if row["status"] == "skipped")
    lines = [
        "【ERROR 根因分析与审计日报】",
        f"日期：{output['date']}",
        f"日志可读：{len(sources) - len(missing)}/{len(sources)} 个项目",
        f"分组：成功 {counts['success']}，失败 {counts['failed']}，跳过 {counts['skipped']}，今日已分析 {counts['already_analyzed']}",
        "根因分类：" + ("，".join(f"{key} {n}" for key, n in sorted(categories.items())) or "无"),
        f"覆盖：{total} 条告警，跳过组涉及 {skipped} 条",
    ]
    if missing:
        lines.append("未覆盖：" + "、".join(missing)[:200])
    if output.get("project", {}).get("pending_retry"):
        lines.append("Project 同步待重试")
    for row in sorted(successes, key=lambda item: -item["occurrences"])[:5]:
        summary = " ".join(analyze_errors.sanitize_for_model(row["summary"]).split())[:160]
        lines.append(f"- [{row['module'][:64]}][{row['category']}][{row['occurrences']}次] {summary}")
    lines.append(f"流程退出码：{output['exit_code']}")
    return "\n".join(lines)


def send(config: dict[str, Any], rows: list[dict[str, Any]], output: dict[str, Any]) -> str:
    target = settings(config)
    if target is None:
        return "disabled"
    script, scenario = target
    # Never forward notifier output. A transport error may contain a webhook URL.
    completed = subprocess.run(
        [sys.executable, str(script), scenario, "--message", message(rows, output)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20,
    )
    return "sent" if completed.returncode == 0 else "failed"
