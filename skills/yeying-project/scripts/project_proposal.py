"""Publish a structured solution with the regular Project profile. Never submit a human decision."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

import project_design_gate as gate
from project_api import request_api
from project_review import ReviewError, revision_request

TEXT = ("background", "recommendation", "rollback", "estimated_time", "estimated_cost")
LISTS = ("flow", "change_scope", "risks", "options", "acceptance_criteria", "test_plan")
OPTIONAL = ("revision_note", "document_url", "summary", "next_step", "rollout", "documentation_impact")


def text(value, limit=4000):
    return isinstance(value, str) and value.strip() and len(value) <= limit


def validate_response(response: dict) -> list[str]:
    gate.require(isinstance(response, dict) and set(response) == {"proposal_id", "decision_revision", "items"}
                 and gate.positive(response["proposal_id"]) and gate.positive(response["decision_revision"])
                 and isinstance(response["items"], list) and 1 <= len(response["items"]) <= 12,
                 "请检查 revision_response 的原方案、决定修订号和意见列表")
    lines = []
    for index, item in enumerate(response["items"], 1):
        gate.require(isinstance(item, dict) and set(item) == {"request", "outcome", "response", "evidence"}
                     and text(item["request"], 500) and item["request"] not in lines
                     and item["outcome"] in ("changed", "retained")
                     and text(item["response"], 1000) and text(item["evidence"], 1000),
                     f"请核对第 {index} 条原意见，填写 changed 或 retained、回应与依据")
        lines.append(item["request"])
    return lines


def request_info(current: dict) -> dict | None:
    try:
        return revision_request(current)
    except ReviewError as exc:
        raise gate.ProjectApiError(str(exc)) from exc


def requested_lines(current: dict, request: dict, document: dict) -> list[str]:
    if current["status"] == "rejected":
        lines = [line.strip() for line in re.split(r"\r\n?|\n", current["evidence"]) if line.strip()]
        gate.require(current["proposal_snapshot"]["submitted_revision"] < request["decision_revision"],
                     "退回决定与原方案版本不符")
    else:
        # Edits to a pending resubmission must answer the same decision, even after reassignment.
        previous = document.get("revision_response")
        lines = validate_response(previous)
        gate.require(all(previous[k] == request[k] for k in ("proposal_id", "decision_revision")),
                     "待审回应与退回决定不符")
    gate.require(len(lines) == request["count"] == len(set(lines)) and all(text(line, 500) for line in lines),
                 "退回意见数量或内容不符，请重新读取")
    return lines


def revision(state: dict, config: dict) -> dict:
    """Read the rejected snapshot, without reusing any previous author's answers or identity."""
    binding, current, _ = gate.project_context(state, config, discussion=False)
    gate.require(current.get("status") == "rejected" and current.get("proposal_mode") == "structured",
                 "只有当前被退回的结构化方案可以恢复修订草稿")
    document = gate.read_proposal(state, config, current)
    gate.require(document.get("task_binding") == binding, "原方案对应的任务已变化，请重新核对")
    validate(document)
    draft = {k: v for k, v in document.items()
             if k not in ("agent", "task_binding", "schema_version", "revision_note", "revision_response")}
    draft["revision_note"] = ""
    request = request_info(current)
    if request:
        lines = requested_lines(current, request, document)
        draft["revision_response"] = {
            "proposal_id": request["proposal_id"], "decision_revision": request["decision_revision"],
            "items": [{"request": line, "outcome": "", "response": "", "evidence": ""} for line in lines],
        }
    return {"project_id": state["project_id"], "task_id": state["task_id"], "base_revision": current["revision"],
            "proposal_id": current["proposal_id"], "proposal_sha256": current["proposal_sha256"],
            "reviewer_id": current["reviewer_id"], "decided_by": current["decided_by"], "evidence": current["evidence"],
            "needs_reassignment": bool(current.get("needs_reassignment")), "draft": draft}


def validate(document: dict) -> None:
    """Keep local drafts flexible. Check the public field set and limits before sending anything."""
    allowed = {*TEXT, *LISTS, *OPTIONAL, "comparison", "design_scope", "decision_points",
               "task_binding", "schema_version", "agent", "revision_response"}
    extra = sorted(set(document) - allowed)
    gate.require(not extra, f"方案含未声明的公开字段 {', '.join(extra)}，请移至本地分析记录")
    for key in TEXT:
        gate.require(text(document.get(key), 160 if key.startswith("estimated_") else 4000),
                     f"结构化方案缺少有效的 {key}")
    for key in OPTIONAL:
        gate.require(key not in document or text(document[key], 2000), f"请检查方案字段 {key}")
    if "revision_response" in document:
        gate.require("revision_note" in document, "请填写 revision_note")
        validate_response(document["revision_response"])
    if "document_url" in document:
        url = urlsplit(document["document_url"])
        gate.require(url.scheme == "https" and url.hostname and url.username is None, "方案文档须使用不带凭据的 HTTPS 链接")
    for key in (*LISTS, "comparison", "decision_points"):
        value = document.get(key)
        if key == "decision_points" and key not in document or key == "comparison" and text(value):
            continue
        minimum, maximum, limit = (2, 8, 80) if key == "flow" else (1, 32, 1000)
        gate.require(isinstance(value, list) and minimum <= len(value) <= maximum
                     and all(text(item, limit) or (key in ("comparison", "options", "acceptance_criteria", "test_plan")
                                                  and isinstance(item, dict) and item) for item in value),
                     f"请检查方案列表 {key}，需要 {minimum} 到 {maximum} 项")
    scope = gate.scope_by_repo(document.get("design_scope"))
    repository = document["task_binding"].get("repository")
    gate.require(not repository or repository in scope, "Project 指定的仓库不在方案中")
    gate.require(len(gate.canonical(document).encode()) <= 65536, "方案超过 64 KiB，请精简并链接设计文档")


def submit(state: dict, config: dict, record: dict, current: dict, previous: dict | None,
           base_revision: int | None) -> dict:
    data = record["data"]
    validate(data)
    revision = current.get("revision", 0)
    gate.require((not current or gate.positive(revision)) and (base_revision is None or revision == base_revision),
                 "关卡已更新，请用 proposal-status 重新核对")
    same = current.get("proposal_sha256") == record["sha256"] and current.get("proposal_id")
    if not same:
        gate.require(current.get("status") != "approved", "方案已通过，请负责人在 Project 重新发起评审")
        gate.require(current.get("status") != "rejected" or data.get("revision_note"),
                     "请用 revision_note 说明如何回应退回意见")
        request = request_info(current)
        if request:
            response = data.get("revision_response")
            gate.require(response and all(response[k] == request[k] for k in ("proposal_id", "decision_revision")),
                         "本轮要求逐项回应，请用 proposal-revision 核对原方案和退回决定")
            original = gate.read_proposal(state, config, current)
            gate.require(original.get("task_binding") == data["task_binding"]
                         and [item["request"] for item in response["items"]] == requested_lines(current, request, original),
                         "任务或退回意见已变化，请按原顺序逐项回应")
        else:
            gate.require("revision_response" not in data, "本轮没有要求逐项回应，请移除旧 revision_response")
        if current.get("proposal_id") and base_revision is None:
            gate.require(previous and previous.get("proposal_id") == current["proposal_id"]
                         and previous["sha256"] == current.get("proposal_sha256"),
                         "本地与待修订版本不匹配，请先用 proposal-status --include-document 核对，再传 --base-revision")
    result = request_api(config, "POST", "/api/project/gates/submit", {
        "task_id": state["task_id"], "revision": revision, "document": gate.canonical(data), "sha256": record["sha256"],
    })
    remote = result["gate"]
    gate.require(type(result.get("created")) is bool and remote.get("proposal_sha256") == record["sha256"]
                 and (not current.get("reviewer_id") or remote.get("reviewer_id") == current["reviewer_id"])
                 and (not result["created"] or (remote.get("revision") == revision + 1 and remote.get("status") == "pending"))
                 and gate.read_proposal(state, config, remote) == data, "Project 未确认本轮方案或评审状态已变化")
    record["proposal_id"] = remote["proposal_id"]
    record["published"] = True
    return {"created": result["created"], "proposal_id": remote["proposal_id"], "revision": remote["revision"],
            "reviewer_id": remote["reviewer_id"], "status": remote["status"]}


def status(state: dict, config: dict, local: dict | None, include_document: bool = False) -> dict:
    binding, current, _ = gate.project_context(state, config, discussion=False)
    result = {k: current.get(k) for k in ("status", "reviewer_id", "proposal_id", "proposal_sha256",
                                          "decided_by", "decided_at", "evidence", "blocker", "needs_reassignment")}
    result.update(task_id=state["task_id"], revision=current.get("revision", 0), matches_local=False)
    if current.get("proposal_id"):
        document = gate.read_proposal(state, config, current)
        request = request_info(current)
        if request:
            requested_lines(current, request, document)
            result["revision_request"] = request
        result["matches_local"] = bool(local and local.get("proposal_id") == current["proposal_id"]
                                        and local["sha256"] == current["proposal_sha256"]
                                        and local["data"] == document and document.get("task_binding") == binding)
        if include_document:
            result["document"] = document
    if current.get("needs_reassignment"):
        result["next_step"] = "reassign_reviewer"
    elif current.get("status") == "rejected":
        result["next_step"] = "revise"
    elif not current.get("proposal_snapshot") and current.get("status") != "approved":
        result["next_step"] = "submit_solution"
    elif not result["matches_local"]:
        result["next_step"] = "check_version"
    else:
        result["next_step"] = "verify_approval" if current.get("status") == "approved" else "wait_for_review"
    return result
