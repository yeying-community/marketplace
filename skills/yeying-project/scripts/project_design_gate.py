"""Project approval and independent design PR evidence for the development lifecycle."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from project_api import ProjectApiError, load_config, request_api


def require(ok: Any, message: str) -> None:
    if not ok:
        raise ProjectApiError(message)


def digest(data: Any) -> str:
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def positive(value: Any) -> bool:
    return type(value) is int and value > 0


def valid_repo(value: Any) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[\w-]+/[\w.-]+", value, re.ASCII)) and (
        value.split("/")[1] not in (".", ".."))


def scope_by_repo(scope: Any) -> dict[str, dict]:
    require(isinstance(scope, list) and scope, "方案必须列出 design_scope")
    result = {}
    for row in scope:
        require(isinstance(row, dict) and valid_repo(row.get("repository")), "方案仓库必须为 owner/name")
        repo = row["repository"]
        require(repo.lower() not in {name.lower() for name in result}, "方案仓库重复")
        docs, indexes = row.get("document_paths"), row.get("index_paths", [])
        require(isinstance(docs, list) and docs and isinstance(indexes, list), f"{repo} 缺少设计文档路径")
        for path in docs + indexes:
            require(isinstance(path, str) and path.startswith("docs/") and path.endswith((".md", ".mdx", ".rst"))
                    and not set(path.split("/")) & {"", ".", ".."} and not re.search(r"[\\\x00-\x1f]", path),
                    f"{repo} 只允许 docs/ 下的明确文档路径")
        require(len(set(docs + indexes)) == len(docs + indexes), f"{repo} 设计文档与索引重复")
        checks = row.get("required_checks")
        require(isinstance(checks, list) and checks and all(
            isinstance(c, str) and re.fullmatch(r"(upstream|origin)/[^/\s]+/\S.*", c) for c in checks),
            f"{repo} 必须列出适用检查，如 upstream/github-actions/check")
        require(type(row.get("review_required")) is bool, f"{repo} 未声明 review_required")
        result[repo] = row
    return result


def validate_design(data: dict, scope: dict) -> None:
    """Structural checks only. Online approval and GitHub revalidation are separate."""
    repo = scope["repository"]
    number, sha = data.get("number"), data.get("commit_sha")
    require(data.get("repository") == repo and data.get("branch") == "main" and
            positive(number) and data.get("url") == f"https://github.com/{repo}/pull/{number}",
            f"{repo} 设计 PR 路由不一致")
    require(isinstance(sha, str) and re.fullmatch("[0-9a-f]{40}", sha), f"{repo} 设计 PR SHA 无效")
    require(data.get("state") == "merged" and data.get("ci_status") == "passed",
            f"{repo} 设计 PR 未合并或 CI 未通过")
    review = data.get("review_status")
    require(review == "approved" or (not scope["review_required"] and review in ("pending", "unknown")),
            f"{repo} 设计 PR 审查状态不符合方案")
    require(data.get("document_paths") == scope["document_paths"], f"{repo} 设计文档清单不一致")
    files = data.get("files")
    require(isinstance(files, list) and files and positive(data.get("changed_files")) and
            len(files) == data["changed_files"], f"{repo} 设计 PR 文件清单不完整")
    allowed = set(scope["document_paths"] + scope.get("index_paths", []))
    changed = set()
    for item in files:
        require(isinstance(item, dict) and item.get("status") in ("added", "modified", "renamed"),
                f"{repo} 设计 PR 文件操作不允许")
        path = item.get("filename")
        require(isinstance(path, str) and path in allowed and path not in changed,
                f"{repo} 设计 PR 含未约定或重复的文件")
        if item["status"] == "renamed" or "previous_filename" in item:
            require(item.get("previous_filename") in allowed, f"{repo} 重命名来源未获批准")
        changed.add(path)
    require(set(scope["document_paths"]) <= changed, f"{repo} 未提交全部设计文档")
    checks = data.get("checks")
    require(isinstance(checks, list) and all(isinstance(c, str) for c in checks) and
            set(scope["required_checks"]) <= set(checks), f"{repo} 缺少适用检查")


def project_context(state: dict, config: dict) -> tuple[dict, dict, list]:
    """Only an explicit null review denotes an ordinary Project task."""
    tid = state["task_id"]
    def read(path: str, **extra):
        return request_api(config, "GET", "/api/project/" + path, {"task_id": tid, **extra})

    task = read("task/one")
    content = read("task/content")
    execution = read("execution/one", view="review")
    require(task.get("id") == tid and task.get("project_id") == state["project_id"] and
            content.get("task_id") == tid and content.get("project_id") == state["project_id"],
            "Project 任务绑定不匹配")
    owners = sorted(u["userid"] for u in task["task_user"] if u.get("owner") == 1)
    require(owners and all(positive(v) for v in owners) and content.get("content") and
            not str(task.get("flow_item_name", "")).startswith("end|") and
            not any(task.get(k) for k in ("archived_at", "complete_at", "deleted_at", "paused")),
            "任务缺少负责人或正文，或已停止")
    require("review" in execution, "Project 未返回执行审核摘要")
    review = execution["review"]
    gates = task.get("delivery_gates") or {}
    revision = None
    if review is not None:
        require(review.get("task_id") == tid and review.get("project_id") == state["project_id"]
                and positive(review.get("revision")) and review.get("paused") is False
                and review.get("state") not in (None, "paused", "blocked", "completed", "cancelled", "canceled"),
                "Agent 任务修订或执行状态无效")
        revision = review["revision"]
        gates = review["gates"]
    else:
        require(not (gates.get("solution") or {}).get("managed"), "缺少受管任务的审核摘要")
    binding = {"project_id": state["project_id"], "task_id": tid, "owners": owners,
               "revision": revision, "repository": (review or {}).get("repository"),
               "content_sha256": digest([task["name"], content["id"], content["created_at"], content["content"]])}
    messages = []
    if task.get("dialog_id"):
        page = request_api(config, "GET", "/api/dialog/msg/list", {"dialog_id": task["dialog_id"], "take": 100})
        messages = [m for m in page["list"] if not m.get("deleted_at") and m.get("dialog_id") == task["dialog_id"]]
    return binding, gates.get("solution") or {}, messages


def solution_text(data: dict) -> str:
    lines = ["**设计范围**"]
    for repo, scope in scope_by_repo(data["design_scope"]).items():
        paths = ", ".join(scope["document_paths"])
        indexes = ", ".join(scope.get("index_paths", [])) or "无"
        checks = ", ".join(scope["required_checks"])
        review = "需要批准" if scope["review_required"] else "记录审查状态"
        lines.append(f"- {repo} · 设计 {paths} · 索引 {indexes} · 检查 {checks} · {review}")
    return "\n".join(lines)


def approval_snapshot(state: dict, config: dict, solution: dict, text: str) -> tuple[dict, list]:
    binding, gate, messages = project_context(state, config)
    require(solution["data"].get("task_binding") == binding, "方案未绑定当前 Project 任务版本，请重新提交评审")
    require(gate.get("status") == "approved" and positive(gate.get("revision")) and
            positive(gate.get("decided_by")) and gate.get("decided_at") and
            not gate.get("needs_reassignment") and not gate.get("blocker"), "Project 人工方案评审未通过或已失效")
    code = digest(solution["data"])
    versions = re.findall(r"\bsolution:([0-9a-f]{16})\b", str(gate.get("evidence") or ""))
    require(solution.get("sha256") == code and versions == [code[:16]],
            "Project 人工评审未引用当前方案版本")
    candidates = [m for m in messages if f"[lifecycle:{state['task_id']}:solution:" in m.get("msg", {}).get("text", "")]
    require(candidates, "无法回读 Project 方案，请核对任务讨论")
    latest = max(candidates, key=lambda m: m["id"])
    require(positive(latest.get("id")) and latest["msg"]["text"] == text and
            latest["created_at"] <= gate["decided_at"],
            "Project 方案内容或版本已变化")
    return {"solution_sha256": code, "solution_message_id": latest["id"], "gate_revision": gate["revision"],
            "decided_by": gate["decided_by"], "decided_at": gate["decided_at"], "task_binding": binding}, messages


@contextmanager
def checkout(path: Path):
    previous = Path.cwd()
    try:
        os.chdir(path)
        yield
    finally:
        os.chdir(previous)


def github_client():
    scripts = Path(__file__).resolve().parents[2] / "yeying-github/scripts"
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    import github_review
    return github_review


def checkout_map(paths: list[Path]) -> dict[str, Path]:
    gh = github_client()
    result = {}
    for path in paths:
        path = path.resolve()
        with checkout(path):
            repo = gh.remote_repository("upstream")
            require(repo not in result, f"{repo} 工作区重复")
            result[repo] = path
    return result


def github_design(scope: dict, number: int) -> dict:
    """Use the installed GitHub skill in the validated repository, never code from a PR."""
    gh = github_client()
    repo = scope["repository"]
    require(positive(number) and gh.remote_repository("upstream") == repo, f"{repo} 工作区或 PR 编号不匹配")
    report = gh.pr_status_report(None, number)
    require(report.get("evidence_status") == "current" and not report.get("fetch_errors"),
            f"{repo} GitHub 证据不完整或已失效")
    pr = report["pr"]
    head = pr["head"]["sha"]
    require(pr["number"] == number and pr.get("merged_at") and report["pr_status"] == "merged",
            f"{repo} 设计 PR 尚未合并")
    credentials = gh.credentials_for(gh.load(None, "api").resolve(repo), require_fork=False, require_pull_request=True)
    api = gh.GitHubApi(credentials.pull_request_token)
    endpoint = f"/repos/{repo}/pulls/{number}"
    files = api.pages(endpoint + "/files?per_page=100")
    final = api.get(endpoint)
    require(final["head"]["sha"] == head and final["merged_at"] == pr["merged_at"] and
            final["updated_at"] == pr["updated_at"], f"{repo} 设计 PR 读取期间变化")
    sources = {repo: "upstream", pr["head"]["repository"]: "origin"}
    checks = []
    links = []
    for item in report["checks"]["check_runs"]:
        if item["effective"]:
            require(item["head_sha"] == head and item["conclusion"] == "success", f"{repo} 检查版本或结果不符")
            checks.append(f"{sources[item['source_repository']]}/{item['app']}/{item['name']}")
            links.append(item["details_url"])
    for item in report["checks"]["commit_statuses"]:
        if item["effective"]:
            require(item["state"] == "success", f"{repo} 提交状态未通过")
            checks.append(f"{sources[item['source_repository']]}/status/{item['context']}")
            links.append(item["target_url"])
    links = [link for link in links if isinstance(link, str) and
             re.fullmatch(r"https://github\.com/[a-zA-Z0-9_./-]+", link)]
    data = {"repository": repo, "head_repository": pr["head"]["repository"], "branch": pr["base"]["ref"],
            "url": pr["url"], "number": number, "commit_sha": head, "state": report["pr_status"],
            "ci_status": report["check_status"], "review_status": report["review_status"],
            "checks": sorted(checks), "check_urls": sorted(links),
            "changed_files": final["changed_files"], "document_paths": scope["document_paths"],
            "files": [{k: f[k] for k in ("status", "filename", "previous_filename") if k in f} for f in files],
            "merged_at": pr["merged_at"], "checked_at": report["checked_at"],
            "required_policy_status": report["checks"]["required_policy_status"]}
    validate_design(data, scope)
    return data
