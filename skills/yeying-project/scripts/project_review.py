"""Small, version-bound review views shared by the signed Project CLI."""

from __future__ import annotations

import argparse
import datetime as dt
import re
from typing import Any


class ReviewError(ValueError):
    pass


FOLLOW_UP_FIELDS = (
    "task_revision", "owner_id", "reason", "next_action", "resume_when", "review_at",
    "started_at", "overdue", "stale", "needs_reassignment", "actor_id", "actor_type",
)
GATE_FIELDS = (
    "revision", "reviewer_id", "status", "blocker", "waiting_since", "can_approve",
    "can_reject", "needs_reassignment", "decided_by", "decided_at", "evidence",
    "proposal_mode", "proposal_id", "proposal_version", "proposal_sha256",
)
METRICS = ("runtime_seconds", "runs", "total_tokens", "cost_microusd")
SOLUTION_FILTERS = {"solution_mine": "mine", "solution_others": "others"}
GITHUB_SYNC_FIELDS = ("state", "attempts", "max_attempts", "last_attempt_at", "next_at", "failure_code", "hold")
TESTER_FIELDS = ("suite", "suite_revision", "case_ids")
HISTORY_FIELDS = ("id", "kind", "action", "status", "revision", "reviewer_id", "decided_by", "actor_id",
                  "created_at", "proposal_version", "legacy")
FACT_FIELDS = {
    "pr": (),
    "ci": ("check_count", "passed", "failed", "pending", "required_count", "missing_count", "missing_checks"),
    "tester": ("run_id", "suite", "suite_revision", "passed", "failed", "skipped", "flaky", "occurred_at",
               "missing_count", "missing_case_ids"),
    "deployment": ("deployment_id", "environment", "gate_revision", "healthy_seconds", "occurred_at"),
}


def add_commands(subparsers) -> None:
    inbox = subparsers.add_parser("execution-inbox", help="用常规令牌读取项目工作台的精简待办")
    inbox.add_argument("--project-id", type=int, required=True)
    inbox.add_argument("--filter", choices=("auto", "review", "waiting", "running", "all", *SOLUTION_FILTERS),
                       default="auto", help="方案待办按等待时间排序，solution_mine 等我处理，solution_others 等他人处理")
    inbox.add_argument("--page", type=int, default=1)

    review = subparsers.add_parser("execution-review", help="一次读取审核摘要、当前证据和执行预算")
    review.add_argument("--task-id", type=int, required=True)
    review.add_argument("--profile", choices=("agent", "project"), default="agent", help="默认使用受限 Agent 令牌")

    history = subparsers.add_parser("execution-history", help="读取人工关卡历史与已完成评审等待时间")
    history.add_argument("--task-id", type=int, required=True)

    follow = subparsers.add_parser("execution-follow-up", help="用常规令牌设置跟进，不改变工作流或批准关卡")
    for name in ("task-id", "revision", "follow-up-version", "owner-id"):
        follow.add_argument("--" + name, type=int, required=True)
    for name in ("reason", "next-action", "resume-when"):
        follow.add_argument("--" + name, required=True)
    follow.add_argument("--review-at", required=True, help="带秒和时区的 ISO 8601 复查时间")


def positive(value: int) -> int:
    if type(value) is not int or value < 1:
        raise ReviewError("项目、任务、跟进人、修订号和页码必须为正整数")
    return value


def _fields(obj: Any, names: tuple[str, ...]) -> dict:
    if not isinstance(obj, dict):
        raise ReviewError("审核响应格式无效，请核对 Project 服务版本")
    return {name: obj[name] for name in names if name in obj}


def _follow_up(value: Any) -> dict | None:
    return None if value is None else _fields(value, FOLLOW_UP_FIELDS)


def _delivery_fields(obj: dict, key: str, allowed: tuple[str, ...]) -> dict:
    """Older servers omit the field. A null value means no current details."""
    if key not in obj or obj[key] is None:
        return _fields(obj, (key,))
    details = _fields(obj[key], allowed)
    for name, value in details.items():
        if name in ("case_ids", "missing_case_ids", "missing_checks"):
            if isinstance(value, list) and all(isinstance(item, str) for item in value):
                continue
        elif value is None or type(value) in (str, int):
            continue
        raise ReviewError("交付摘要格式无效，请核对 Project 服务版本")
    return {key: details}


def review_view(data: Any, task_id: int) -> dict:
    if not isinstance(data, dict) or "review" not in data:
        raise ReviewError("Project 未返回审核摘要，请核对服务版本")
    review = data["review"]
    if review is None:
        raise ReviewError("任务尚未启用 Agent 协作")
    if (not isinstance(review, dict) or type(review.get("task_id")) is not int or review["task_id"] != task_id
            or type(review.get("revision")) is not int or review["revision"] < 1
            or type(review.get("follow_up_version")) is not int or review["follow_up_version"] < 0):
        raise ReviewError("审核摘要的任务或版本无效，请重新读取")
    result = _fields(review, (
        "task_id", "project_id", "goal", "state", "revision", "paused", "acceptance", "repository",
        "head_sha", "pull_number", "environment", "missing", "waiting_reason", "waiting_source", "review_at", "follow_up_version",
    ))
    result["risk"] = _fields(review.get("risk"), ("level", "previous", "reason", "revision"))
    result["permissions"] = _fields(review.get("permissions"), (
        "configure_gates", "manage", "request", "set_follow_up", "resolve_follow_up", "sync_github",
    ))
    result["follow_up"] = _follow_up(review.get("follow_up"))
    result["next_step"] = None if review.get("next_step") is None else _fields(review["next_step"], ("action", "kind", "owner_ids"))
    result["report"] = None if review.get("report") is None else _fields(review["report"], (
        "run_id", "status", "summary", "reported_by", "client", "model", "updated_at", "expired",
    ))
    gates = _fields(review.get("gates"), ("solution", "deployment", "acceptance"))
    result["gates"] = {name: _fields(item, GATE_FIELDS) for name, item in gates.items()}
    evidence = review.get("evidence")
    # Laravel serializes an empty PHP array as [].
    result.update(_delivery_fields(review, "github_sync", GITHUB_SYNC_FIELDS))
    result.update(_delivery_fields(review, "tester_required", TESTER_FIELDS))
    proofs = _fields({} if evidence == [] else evidence, tuple(FACT_FIELDS))
    result["evidence"] = {}
    for name, item in proofs.items():
        proof = _fields(item, ("required", "status", "source", "url", "received_at"))
        proof.update(_delivery_fields(item, "facts", FACT_FIELDS[name]))
        result["evidence"][name] = proof
    raw_budget = data.get("budget")
    budget = _fields(raw_budget, ("enabled", "request_blockers"))
    for name, allowed in {
        "limits": tuple("max_" + key for key in METRICS),
        "remaining": METRICS,
        "usage": METRICS + (
            "reported_runtime_seconds", "reported_total_tokens", "reported_cost_microusd",
            "unknown_runtime_runs", "unknown_token_runs", "unknown_cost_runs",
            "runtime_source", "usage_source", "billing_verified",
        ),
    }.items():
        if name in raw_budget:
            budget[name] = _fields(raw_budget[name], allowed)
    return {"server_time": data.get("server_time"), "review": result, "budget": budget}


def inbox_view(data: Any, project_id: int, requested_filter: str = "auto") -> dict:
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise ReviewError("工作台响应格式无效")
    result = _fields(data, ("server_time", "filter", "page", "last_page", "total"))
    queue = SOLUTION_FILTERS.get(requested_filter)
    if "solution_counts" in data:
        counts = _fields(data["solution_counts"], ("mine", "others"))
        if len(counts) != 2 or any(type(value) is not int or value < 0 for value in counts.values()):
            raise ReviewError("方案待办数量无效，请重新读取")
        result["solution_counts"] = counts
    if queue and (result.get("filter") != requested_filter or "solution_counts" not in result
                  or type(result.get("total")) is not int or result["total"] != result["solution_counts"][queue]):
        raise ReviewError("服务未返回对应的方案待办，请核对 Project 服务版本")
    result["items"] = []
    for item in data["items"]:
        row = _fields(item, ("state", "reviews", "rejected", "reviewer_left", "failed_evidence", "needs_proposal",
                             "review_at", "waiting_since", "overdue", "waiting_reason", "expired"))
        task = _fields(item.get("task"), ("id", "name", "project_id"))
        if type(task.get("project_id")) is not int or task["project_id"] != project_id:
            raise ReviewError("工作台返回了其他项目的任务")
        row["task"] = task
        if item.get("solution_review") is not None:
            card = _fields(item["solution_review"], (
                "status", "revision", "action", "owner_ids", "queue", "waiting_since", "waiting_seconds", "proposal_id",
                "proposal_version", "summary", "decision_point", "revision_note", "return_reason",
            ))
            seconds = card.get("waiting_seconds")
            if (card.get("queue") not in (None, "mine", "others")
                    or (seconds is not None and (type(seconds) is not int or seconds < 0))):
                raise ReviewError("方案待办归属或等待时间无效，请重新读取")
            row["solution_review"] = card
        if queue and row.get("solution_review", {}).get("queue") != queue:
            raise ReviewError("方案待办归属与请求不符，请重新读取")
        row.update(_fields(item.get("automation"), ("revision", "risk_level", "paused", "follow_up_version")))
        row["follow_up"] = _follow_up(item.get("follow_up"))
        row["run"] = None if item.get("run") is None else _fields(item["run"], ("id", "status"))
        result["items"].append(row)
    return result


def history_view(data: Any, task_id: int) -> dict:
    if not isinstance(data, list) or len(data) > 100:
        raise ReviewError("关卡历史响应格式无效")
    result = []
    for raw in data:
        item = _fields(raw, HISTORY_FIELDS)
        if (not item or item.get("kind") not in ("solution", "deployment", "acceptance")
                or item.get("action") not in ("submitted", "decision", "reassigned", "invalidated")
                or type(item.get("id")) is not int or item["id"] < 1
                or type(item.get("revision")) is not int or item["revision"] < 0
                or any(isinstance(value, (list, dict)) for value in item.values())):
            raise ReviewError("关卡历史记录无效")
        wait = raw.get("wait")
        if wait is not None:
            clean = _fields(wait, ("phase", "from_id", "seconds"))
            if (item["kind"] != "solution" or clean.get("phase") not in ("review", "revision")
                    or type(clean.get("from_id")) is not int or not 0 < clean["from_id"] < item["id"]
                    or type(clean.get("seconds")) is not int or clean["seconds"] < 0
                    or (clean["phase"] == "review" and (item["action"] != "decision"
                                                       or item.get("status") not in ("approved", "rejected")))
                    or (clean["phase"] == "revision" and (item["action"] != "submitted"
                                                         or item.get("status") != "pending"))):
                raise ReviewError("评审等待时间与事件不匹配")
            item["wait"] = clean
        result.append(item)
    return {"task_id": positive(task_id), "items": result}


def follow_up_request(args: argparse.Namespace) -> dict:
    if args.follow_up_version < 0:
        raise ReviewError("跟进版本不能为负数")
    change = {"action": "set", "owner_id": positive(args.owner_id), "review_at": args.review_at}
    for key in ("reason", "next_action", "resume_when"):
        text = getattr(args, key).strip()
        if not text or len(text) > 500:
            raise ReviewError("跟进原因、下一步和恢复条件各需要 1 到 500 字")
        change[key] = text
    try:
        if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-](?:(?:0\d|1[0-3]):[0-5]\d|14:00))", args.review_at):
            raise ValueError
        dt.datetime.fromisoformat(args.review_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ReviewError("复查时间必须是包含秒和时区的 ISO 8601 时间") from exc
    return {"task_id": positive(args.task_id), "revision": positive(args.revision),
            "follow_up_version": args.follow_up_version, "change": change}


def follow_up_result(data: Any, payload: dict) -> dict:
    if (not isinstance(data, dict) or type(data.get("version")) is not int
            or data["version"] != payload["follow_up_version"] + 1 or not isinstance(data.get("follow_up"), dict)
            or data["follow_up"].get("task_revision") != payload["revision"]
            or data["follow_up"].get("owner_id") != payload["change"]["owner_id"]):
        raise ReviewError("跟进回执与请求不一致，请先用 execution-review 重新读取")
    return {"task_id": payload["task_id"], "version": data["version"], "follow_up": _follow_up(data["follow_up"])}
