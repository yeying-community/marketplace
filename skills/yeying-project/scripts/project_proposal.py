"""Publish a structured solution with the regular Project profile. Never submit a human decision."""

from __future__ import annotations

from urllib.parse import urlsplit

import project_design_gate as gate
from project_api import request_api

TEXT = ("background", "recommendation", "rollback", "estimated_time", "estimated_cost")
LISTS = ("flow", "change_scope", "risks", "options", "acceptance_criteria", "test_plan")
OPTIONAL = ("revision_note", "document_url", "summary", "next_step", "rollout", "documentation_impact")


def text(value, limit=4000):
    return isinstance(value, str) and value.strip() and len(value) <= limit


def validate(document: dict) -> None:
    """Keep local drafts flexible. Check the public field set and limits before sending anything."""
    allowed = {*TEXT, *LISTS, *OPTIONAL, "comparison", "design_scope", "decision_points",
               "task_binding", "schema_version", "agent"}
    extra = sorted(set(document) - allowed)
    gate.require(not extra, f"方案含未声明的公开字段 {', '.join(extra)}，请移至本地分析记录")
    for key in TEXT:
        gate.require(text(document.get(key), 160 if key.startswith("estimated_") else 4000),
                     f"结构化方案缺少有效的 {key}")
    for key in OPTIONAL:
        gate.require(key not in document or text(document[key], 2000), f"请检查方案字段 {key}")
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
