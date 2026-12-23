#!/usr/bin/env python3
"""Collect read-only, SHA-bound evidence for the YeYing GitHub PR workflow."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

from github_auth import credentials_for
from github_config import ConfigError, load


API_ROOT = "https://api.github.com"
API_VERSION = "2022-11-28"
MAX_COMMENT_CHARS = 10_000
FEEDBACK_STATUSES = {
    "untriaged",
    "actionable",
    "needs_clarification",
    "addressed_pending_review",
    "resolved",
    "declined_with_reason",
    "stale",
}
SECRET_PATTERNS = (
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)(\bBearer\s+)[A-Za-z0-9._~+/=-]{12,}"),
    re.compile(r"(?i)(\b(?:password|passwd|secret|token)\s*[:=]\s*)[^\s,;]{8,}"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----[\s\S]*?-----END (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
)


class GitHubApiError(RuntimeError):
    def __init__(self, status: int | None, reason: str):
        super().__init__(reason)
        self.status = status


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def git_bytes(*args: str) -> bytes:
    try:
        result = subprocess.run(
            ["git", *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=60,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"git {' '.join(args)} timed out after 60 seconds") from exc
    if result.returncode:
        raise RuntimeError(f"git {' '.join(args)} failed with exit {result.returncode}")
    return result.stdout


def git_text(*args: str) -> str:
    return git_bytes(*args).decode("utf-8", errors="strict").strip()


def remote_repository(remote: str) -> str:
    url = git_text("remote", "get-url", remote)
    patterns = (
        r"^git@github\.com:(?P<owner>[^/]+)/(?P<repo>.+?)(?:\.git)?$",
        r"^ssh://git@github\.com/(?P<owner>[^/]+)/(?P<repo>.+?)(?:\.git)?$",
        r"^https://github\.com/(?P<owner>[^/]+)/(?P<repo>.+?)(?:\.git)?$",
    )
    for pattern in patterns:
        match = re.fullmatch(pattern, url)
        if match:
            owner = match.group("owner")
            repository = match.group("repo")
            allowed = r"[A-Za-z0-9_.-]+"
            if re.fullmatch(allowed, owner) and re.fullmatch(allowed, repository):
                return f"{owner}/{repository}"
            break
    raise RuntimeError(f"Unsupported GitHub remote URL for {remote}")


def remote_branch_sha(remote: str, branch: str) -> str:
    raw = git_text("ls-remote", "--exit-code", remote, f"refs/heads/{branch}")
    rows = [line.split() for line in raw.splitlines() if line.strip()]
    if len(rows) != 1 or len(rows[0]) < 2:
        raise RuntimeError(f"Could not resolve {remote}/{branch} to one remote commit")
    return rows[0][0]


def changed_files(base_sha: str, head_sha: str) -> list[dict[str, str]]:
    raw = git_bytes(
        "-c",
        "core.quotepath=false",
        "diff",
        "--name-status",
        "-z",
        "--find-renames",
        base_sha,
        head_sha,
        "--",
    )
    fields = raw.decode("utf-8", errors="strict").split("\0")
    changes: list[dict[str, str]] = []
    index = 0
    while index < len(fields) and fields[index]:
        status = fields[index]
        index += 1
        if status.startswith(("R", "C")):
            if index + 1 >= len(fields):
                raise RuntimeError("Git returned an incomplete rename/copy path record")
            old_path, new_path = fields[index : index + 2]
            index += 2
            changes.append({"status": status[0], "old_path": old_path, "path": new_path})
        else:
            if index >= len(fields):
                raise RuntimeError("Git returned an incomplete changed-path record")
            changes.append({"status": status[0], "path": fields[index]})
            index += 1
    return changes


def commit_summaries(base_sha: str, head_sha: str) -> list[dict[str, str]]:
    raw = git_bytes(
        "log",
        "--reverse",
        "--format=%H%x00%s%x00%an%x00%aI",
        f"{base_sha}..{head_sha}",
    ).decode("utf-8", errors="strict")
    result: list[dict[str, str]] = []
    for line in raw.splitlines():
        fields = line.split("\0", 3)
        if len(fields) == 4:
            result.append({"sha": fields[0], "subject": fields[1], "author": fields[2], "authored_at": fields[3]})
    return result


def preflight_report() -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    errors: list[str] = []
    started_at = utc_now()
    report: dict[str, Any] = {
        "schema": "yeying.github.review-evidence.v1",
        "kind": "preflight",
        "started_at": started_at,
        "checked_at": started_at,
        "evidence_status": "incomplete",
        "preflight_status": "blocked",
        "code_review_status": "not_assessed",
        "checks": checks,
        "errors": errors,
    }
    try:
        git_text("rev-parse", "--show-toplevel")
        branch = git_text("branch", "--show-current")
        head_sha = git_text("rev-parse", "HEAD^{commit}")
        origin = remote_repository("origin")
        upstream = remote_repository("upstream")
        if origin.casefold() == upstream.casefold():
            raise RuntimeError("origin and upstream resolve to the same GitHub repository")
    except (RuntimeError, UnicodeDecodeError) as exc:
        errors.append(str(exc))
        return report

    report["repository"] = {"origin": origin, "upstream": upstream}
    report["head"] = {"ref": branch, "sha": head_sha}
    checks.append({"id": "repository_identity", "status": "passed", "origin": origin, "upstream": upstream})

    status = git_text("status", "--porcelain=v1", "--untracked-files=all")
    clean = not status
    report["working_tree"] = {"clean": clean, "entries": status.splitlines() if status else []}
    checks.append({"id": "working_tree", "status": "passed" if clean else "failed"})
    if branch != "main":
        checks.append({"id": "source_branch", "status": "failed", "expected": "main", "actual": branch or "detached HEAD"})
    else:
        checks.append({"id": "source_branch", "status": "passed", "actual": branch})

    try:
        base_sha = git_text("rev-parse", "--verify", "refs/remotes/upstream/main^{commit}")
        merge_base = git_text("merge-base", base_sha, head_sha)
        upstream_remote_sha = remote_branch_sha("upstream", "main")
        origin_remote_sha = remote_branch_sha("origin", "main")
    except (RuntimeError, UnicodeDecodeError) as exc:
        errors.append(str(exc))
        report["preflight_status"] = "incomplete"
        checks.append({"id": "remote_refs", "status": "unknown", "reason": str(exc)})
        return report

    base_current = base_sha == upstream_remote_sha
    report["base"] = {"ref": "upstream/main", "sha": base_sha, "remote_sha": upstream_remote_sha, "current": base_current}
    report["merge_base_sha"] = merge_base
    checks.append({"id": "upstream_base_current", "status": "passed" if base_current else "failed", "local_sha": base_sha, "remote_sha": upstream_remote_sha})

    try:
        diff = git_bytes(
            "-c", "core.quotepath=false", "diff", "--no-ext-diff", "--no-textconv", "--binary", "--full-index", merge_base, head_sha, "--"
        )
        files = changed_files(merge_base, head_sha)
        commits = commit_summaries(base_sha, head_sha)
        try:
            origin_tracking_sha = git_text("rev-parse", "--verify", "refs/remotes/origin/main^{commit}")
            ahead_behind = git_text("rev-list", "--left-right", "--count", f"{origin_tracking_sha}...{head_sha}").split()
            if len(ahead_behind) != 2:
                raise RuntimeError("Git returned an invalid origin/main comparison")
            origin_comparison = {
                "tracking_sha": origin_tracking_sha,
                "remote_sha": origin_remote_sha,
                "tracking_current": origin_tracking_sha == origin_remote_sha,
                "tracking_only_commits": int(ahead_behind[0]),
                "local_only_commits": int(ahead_behind[1]),
            }
        except RuntimeError as exc:
            origin_comparison = {"remote_sha": origin_remote_sha, "status": "unknown", "reason": str(exc)}
    except (RuntimeError, UnicodeDecodeError) as exc:
        errors.append(str(exc))
        report["preflight_status"] = "incomplete"
        checks.append({"id": "change_range", "status": "unknown", "reason": str(exc)})
        return report

    report["diff_sha256"] = hashlib.sha256(diff).hexdigest()
    report["diff_base_sha"] = merge_base
    report["diff_bytes"] = len(diff)
    report["changed_files"] = files
    report["commits"] = commits
    report["origin_comparison"] = origin_comparison
    checks.append({"id": "change_range", "status": "passed" if commits else "failed", "commit_count": len(commits), "file_count": len(files)})

    try:
        final_head = git_text("rev-parse", "HEAD^{commit}")
        final_base = git_text("rev-parse", "--verify", "refs/remotes/upstream/main^{commit}")
        final_remote_base = remote_branch_sha("upstream", "main")
        final_branch = git_text("branch", "--show-current")
        final_status = git_text("status", "--porcelain=v1", "--untracked-files=all")
        stable = (
            final_head == head_sha and final_base == base_sha and final_remote_base == upstream_remote_sha
            and final_branch == branch and final_status == status
        )
        checks.append({
            "id": "snapshot_stability",
            "status": "passed" if stable else "failed",
            "head_stable": final_head == head_sha,
            "tracking_base_stable": final_base == base_sha,
            "remote_base_stable": final_remote_base == upstream_remote_sha,
            "branch_stable": final_branch == branch,
            "worktree_stable": final_status == status,
        })
        if not stable:
            errors.append("HEAD, upstream/main, branch, or worktree changed while collecting review evidence; rerun preflight.")
    except (RuntimeError, UnicodeDecodeError) as exc:
        stable = False
        checks.append({"id": "snapshot_stability", "status": "unknown", "reason": str(exc)})
        errors.append(f"Could not verify snapshot stability: {exc}")

    blockers = not clean or branch != "main" or not base_current or not commits or not stable
    report["evidence_status"] = "current" if base_current else "stale"
    if not stable:
        report["evidence_status"] = "stale" if not errors[-1].startswith("Could not") else "incomplete"
    report["preflight_status"] = "blocked" if blockers else "evidence_ready"
    report["checked_at"] = utc_now()
    return report


def redact_text(value: str) -> tuple[str, bool]:
    redacted = value
    changed = False
    for pattern in SECRET_PATTERNS:
        def replace(match: re.Match[str]) -> str:
            prefix = match.group(1) if match.lastindex else ""
            return prefix + "[REDACTED]"

        redacted, count = pattern.subn(replace, redacted)
        changed = changed or bool(count)
    truncated = len(redacted) > MAX_COMMENT_CHARS
    if truncated:
        redacted = redacted[:MAX_COMMENT_CHARS] + "\n[TRUNCATED]"
    return redacted, changed or truncated


class RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        raise GitHubApiError(code, "GitHub API redirect rejected; verify the repository route before retrying")


class GitHubApi:
    def __init__(self, token: str):
        self._token = token

    def request(self, url: str, *, method: str = "GET", body: dict[str, Any] | None = None) -> tuple[Any, str | None]:
        validate_api_url(url)
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": API_VERSION,
                "Content-Type": "application/json",
                "User-Agent": "yeying-github-review",
            },
        )
        try:
            opener = urllib.request.build_opener(RejectRedirects())
            with opener.open(request, timeout=30) as response:
                raw = response.read()
                link = response.headers.get("Link")
        except urllib.error.HTTPError as exc:
            raise GitHubApiError(exc.code, f"GitHub API returned HTTP {exc.code}") from exc
        except (TimeoutError, urllib.error.URLError, OSError) as exc:
            raise GitHubApiError(None, f"GitHub API request failed: {type(exc).__name__}") from exc
        if not raw:
            return None, link
        try:
            return json.loads(raw.decode("utf-8")), link
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise GitHubApiError(None, "GitHub API returned invalid JSON") from exc

    def get(self, path: str) -> Any:
        payload, _ = self.request(API_ROOT + path)
        return payload

    def pages(self, path: str, *, collection_key: str | None = None) -> list[Any]:
        url: str | None = API_ROOT + path
        values: list[Any] = []
        visited: set[str] = set()
        while url:
            validate_api_url(url)
            if url in visited:
                raise GitHubApiError(None, "GitHub pagination repeated a page URL")
            visited.add(url)
            payload, link = self.request(url)
            if isinstance(payload, dict) and collection_key:
                payload = payload.get(collection_key)
            if not isinstance(payload, list):
                raise GitHubApiError(None, "GitHub API returned a non-list page")
            values.extend(payload)
            url = next_page_url(link)
        return values

    def graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        payload, _ = self.request(API_ROOT + "/graphql", method="POST", body={"query": query, "variables": variables})
        if not isinstance(payload, dict):
            raise GitHubApiError(None, "GitHub GraphQL API returned an invalid response")
        if payload.get("errors"):
            raise GitHubApiError(None, "GitHub GraphQL API returned errors")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise GitHubApiError(None, "GitHub GraphQL API returned no data")
        return data


def validate_api_url(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.netloc != "api.github.com" or parsed.username or parsed.password:
        raise GitHubApiError(None, "GitHub returned a pagination URL outside api.github.com")


def next_page_url(link_header: str | None) -> str | None:
    if not link_header:
        return None
    for part in link_header.split(","):
        match = re.fullmatch(r'\s*<([^>]+)>\s*;\s*rel="([^"]+)"\s*', part.strip())
        if match and match.group(2) == "next":
            return match.group(1)
    return None


def safe_comment(comment: dict[str, Any]) -> dict[str, Any]:
    body, redacted = redact_text(str(comment.get("body") or ""))
    author = comment.get("user") or comment.get("author") or {}
    commit = comment.get("commit")
    if isinstance(commit, dict):
        commit_sha = commit.get("oid")
    else:
        commit_sha = comment.get("commit_id")
    original_commit = comment.get("originalCommit")
    return {
        "id": comment.get("id", comment.get("databaseId")),
        "author": author.get("login") if isinstance(author, dict) else None,
        "body": body,
        "body_sanitized": redacted,
        "url": comment.get("html_url", comment.get("url")),
        "created_at": comment.get("created_at", comment.get("createdAt")),
        "updated_at": comment.get("updated_at", comment.get("updatedAt")),
        "commit_sha": commit_sha,
        "original_commit_sha": original_commit.get("oid") if isinstance(original_commit, dict) else comment.get("original_commit_id"),
        "path": comment.get("path"),
        "line": comment.get("line"),
        "original_line": comment.get("original_line", comment.get("originalLine")),
        "state": "untriaged",
    }


def fetch_review_threads(api: GitHubApi, owner: str, repository: str, number: int) -> list[dict[str, Any]]:
    def connection_page(value: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        if not isinstance(value, dict) or not isinstance(value.get("nodes"), list):
            raise GitHubApiError(None, "GitHub GraphQL returned an incomplete connection")
        page = value.get("pageInfo")
        if not isinstance(page, dict) or not isinstance(page.get("hasNextPage"), bool):
            raise GitHubApiError(None, "GitHub GraphQL returned incomplete pagination metadata")
        if any(not isinstance(item, dict) for item in value["nodes"]):
            raise GitHubApiError(None, "GitHub GraphQL returned an invalid connection node")
        return value["nodes"], page

    query = """query($owner:String!,$name:String!,$number:Int!,$after:String){
      repository(owner:$owner,name:$name){pullRequest(number:$number){reviewThreads(first:100,after:$after){
        pageInfo{hasNextPage endCursor}
        nodes{id isResolved isOutdated path line startLine comments(first:100){
          pageInfo{hasNextPage endCursor}
          nodes{databaseId url body createdAt updatedAt author{login} commit{oid} originalCommit{oid}}
        }}
      }}}
    }"""
    comment_query = """query($id:ID!,$after:String){node(id:$id){... on PullRequestReviewThread{comments(first:100,after:$after){
      pageInfo{hasNextPage endCursor}
      nodes{databaseId url body createdAt updatedAt author{login} commit{oid} originalCommit{oid}}
    }}}}"""
    threads: list[dict[str, Any]] = []
    cursor: str | None = None
    visited_cursors: set[str] = set()
    while True:
        data = api.graphql(query, {"owner": owner, "name": repository, "number": number, "after": cursor})
        pr = ((data.get("repository") or {}).get("pullRequest") or {})
        connection = pr.get("reviewThreads")
        nodes, page_info = connection_page(connection)
        for thread in nodes:
            comment_nodes, comment_page = connection_page(thread.get("comments"))
            comments = list(comment_nodes)
            comment_cursor = comment_page.get("endCursor")
            visited_comment_cursors: set[str] = set()
            while comment_page["hasNextPage"]:
                if not comment_cursor or comment_cursor in visited_comment_cursors:
                    raise GitHubApiError(None, "GitHub GraphQL comment pagination did not advance")
                visited_comment_cursors.add(comment_cursor)
                old_cursor = comment_cursor
                data_more = api.graphql(comment_query, {"id": thread["id"], "after": comment_cursor})
                node = data_more.get("node") or {}
                more_comments, comment_page = connection_page(node.get("comments"))
                comments.extend(more_comments)
                comment_cursor = comment_page.get("endCursor")
                if comment_page["hasNextPage"] and (not comment_cursor or comment_cursor == old_cursor):
                    raise GitHubApiError(None, "GitHub GraphQL comment pagination did not advance")
            threads.append({
                "id": thread.get("id"),
                "resolved": bool(thread.get("isResolved")),
                "outdated": bool(thread.get("isOutdated")),
                "path": thread.get("path"),
                "line": thread.get("line"),
                "start_line": thread.get("startLine"),
                "comments": [safe_comment(comment) for comment in comments],
            })
        if not page_info.get("hasNextPage"):
            break
        next_cursor = page_info.get("endCursor")
        if not next_cursor or next_cursor in visited_cursors:
            raise GitHubApiError(None, "GitHub GraphQL review-thread pagination did not advance")
        visited_cursors.add(next_cursor)
        cursor = next_cursor
    return threads


def review_summary(reviews: list[dict[str, Any]], current_head: str) -> dict[str, Any]:
    latest_by_author: dict[str, dict[str, Any]] = {}
    pending_review_count = 0
    for review in reviews:
        if str(review.get("state") or "").upper() == "PENDING":
            pending_review_count += 1
            continue
        if str(review.get("state") or "").upper() == "COMMENTED":
            continue
        user = review.get("user") or {}
        author = str(user.get("login") or review.get("id"))
        previous = latest_by_author.get(author)
        timestamp = str(review.get("submitted_at") or "")
        previous_timestamp = str((previous or {}).get("submitted_at") or "")
        if previous is None or timestamp >= previous_timestamp:
            latest_by_author[author] = review
    latest = list(latest_by_author.values())
    current = [review for review in latest if review.get("commit_id") == current_head]
    states = [str(review.get("state") or "").upper() for review in current]
    if "CHANGES_REQUESTED" in states:
        status = "changes_requested"
    elif "APPROVED" in states:
        status = "approved"
    else:
        status = "unknown"
    return {
        "status": status,
        "requirements_status": "unknown",
        "pending_review_count": pending_review_count,
        "current_head_review_count": len(current),
        "stale_or_unassociated_review_count": len(latest) - len(current),
        "latest_reviews": [
            normalized_review(review)
            for review in latest
        ],
    }


def normalized_review(review: dict[str, Any]) -> dict[str, Any]:
    comment = safe_comment(review)
    return {
        "id": review.get("id"),
        "author": (review.get("user") or {}).get("login"),
        "state": review.get("state"),
        "submitted_at": review.get("submitted_at"),
        "commit_sha": review.get("commit_id"),
        "body": comment.get("body"),
        "body_sanitized": comment.get("body_sanitized"),
        "url": review.get("html_url"),
    }


def check_summary(check_runs: list[dict[str, Any]], statuses: list[dict[str, Any]], errors: list[str]) -> dict[str, Any]:
    runs = [
        {
            "name": item.get("name"),
            "id": item.get("id"),
            "source_repository": item.get("source_repository"),
            "status": item.get("status"),
            "conclusion": item.get("conclusion"),
            "head_sha": item.get("head_sha"),
            "details_url": item.get("details_url"),
            "started_at": item.get("started_at"),
            "completed_at": item.get("completed_at"),
            "app": (item.get("app") or {}).get("slug"),
        }
        for item in check_runs
    ]
    status_items = [
        {
            "context": item.get("context"),
            "id": item.get("id"),
            "source_repository": item.get("source_repository"),
            "state": item.get("state"),
            "target_url": item.get("target_url"),
            "description": item.get("description"),
            "created_at": item.get("created_at"),
            "updated_at": item.get("updated_at"),
        }
        for item in statuses
    ]
    def newest_by_key(items: list[dict[str, Any]], key_for: Callable[[dict[str, Any]], str | None], timestamp_fields: tuple[str, ...]) -> list[dict[str, Any]]:
        latest: dict[str, tuple[tuple[int, str], dict[str, Any]]] = {}
        for index, item in enumerate(items):
            key = key_for(item)
            if not key:
                key = f"__unkeyed_{index}"
            timestamp = next((str(item.get(field) or "") for field in timestamp_fields if item.get(field)), "")
            item_id = item.get("id")
            order = (item_id if isinstance(item_id, int) else 0, timestamp)
            previous = latest.get(str(key))
            if previous is None or order > previous[0]:
                latest[str(key)] = (order, item)
        return [record[1] for record in latest.values()]

    effective_runs = newest_by_key(
        check_runs,
        lambda item: f"{item.get('source_repository') or 'unknown'}:{(item.get('app') or {}).get('id') or (item.get('app') or {}).get('slug') or 'unknown'}:{item.get('name') or 'unknown'}",
        ("started_at", "completed_at", "created_at"),
    )
    effective_statuses = newest_by_key(
        statuses,
        lambda item: f"{item.get('source_repository') or 'unknown'}:{item.get('context') or 'unknown'}",
        ("updated_at", "created_at"),
    )
    run_states = [str(item.get("status") or "").lower() for item in effective_runs]
    conclusions = [str(item.get("conclusion") or "").lower() for item in effective_runs if str(item.get("status") or "").lower() == "completed"]
    status_states = [str(item.get("state") or "").lower() for item in effective_statuses]
    effective_run_ids = {id(item) for item in effective_runs}
    effective_status_ids = {id(item) for item in effective_statuses}
    for original, rendered in zip(check_runs, runs):
        rendered["effective"] = id(original) in effective_run_ids
    for original, rendered in zip(statuses, status_items):
        rendered["effective"] = id(original) in effective_status_ids
    if any(state in {"failure", "error"} for state in status_states) or any(value in {"failure", "timed_out", "cancelled"} for value in conclusions):
        overall = "failed"
    elif "action_required" in conclusions:
        overall = "action_required"
    elif any(state in {"queued", "in_progress", "waiting", "requested", "pending"} for state in run_states) or "pending" in status_states:
        overall = "pending"
    elif errors:
        overall = "partial"
    elif not check_runs and not statuses:
        overall = "unknown"
    elif (effective_runs or effective_statuses) and len(conclusions) == len(effective_runs) and all(value == "success" for value in conclusions) and all(state == "success" for state in status_states):
        overall = "passed"
    else:
        overall = "unknown"
    return {
        "status": overall,
        "basis": "observed_checks_only",
        "required_policy_status": "unknown",
        "required_policy_reason": "Repository rulesets and complete required-check policy were not verified by this read-only request.",
        "check_runs": runs,
        "commit_statuses": status_items,
    }


def pr_lifecycle_status(pr: dict[str, Any]) -> tuple[str, str]:
    state = "merged" if pr.get("merged_at") else str(pr.get("state") or "unknown")
    if state == "open" and pr.get("draft"):
        state = "draft"
    if state in {"draft", "closed", "merged"} or pr.get("mergeable") is False:
        mergeability = "blocked"
    elif pr.get("mergeable_state") in {"blocked", "dirty", "behind", "draft"}:
        mergeability = "blocked"
    elif state == "open" and pr.get("mergeable") is True and pr.get("mergeable_state") == "clean":
        mergeability = "ready"
    else:
        mergeability = "unknown"
    return state, mergeability


def pr_status_report(config_path: str | None, pr_number: int | None = None) -> dict[str, Any]:
    origin = remote_repository("origin")
    upstream = remote_repository("upstream")
    if origin.casefold() == upstream.casefold():
        raise RuntimeError("origin and upstream resolve to the same GitHub repository")
    origin_owner, _origin_name = origin.split("/", 1)
    upstream_owner, upstream_name = upstream.split("/", 1)
    settings = load(config_path, "api").resolve(upstream)
    credentials = credentials_for(settings, require_fork=False, require_pull_request=True)
    api = GitHubApi(credentials.pull_request_token)
    started_at = utc_now()
    report: dict[str, Any] = {
        "schema": "yeying.github.review-evidence.v1",
        "kind": "pr_status",
        "started_at": started_at,
        "checked_at": started_at,
        "repository": {"origin": origin, "upstream": upstream},
        "evidence_status": "current",
        "fetch_errors": [],
    }

    if pr_number is None:
        query = urllib.parse.urlencode({"state": "all", "head": f"{origin_owner}:main", "base": "main", "per_page": 100})
        candidates = api.pages(f"/repos/{upstream}/pulls?{query}")
        matching = [
            item for item in candidates
            if ((item.get("head") or {}).get("ref") == "main")
            and ((item.get("base") or {}).get("ref") == "main")
            and str((((item.get("head") or {}).get("repo") or {}).get("full_name") or "")).casefold() == origin.casefold()
        ]
        if not matching:
            report.update({"pr_status": "not_found", "evidence_status": "incomplete", "feedback_status": "unknown", "check_status": "unknown"})
            return report
        open_prs = [item for item in matching if item.get("state") == "open"]
        pool = open_prs or matching
        pool.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
        selected = pool[0]
        if len(open_prs) > 1:
            report["fetch_errors"].append({
                "section": "pr_discovery",
                "reason": "Multiple open PRs matched origin/main to upstream/main; newest updated PR was selected.",
            })
        pr_number = int(selected["number"])

    pr = api.get(f"/repos/{upstream}/pulls/{pr_number}")
    head = pr.get("head") or {}
    base = pr.get("base") or {}
    head_repo = (head.get("repo") or {}).get("full_name")
    base_repo = (base.get("repo") or {}).get("full_name")
    if str(head_repo or "").casefold() != origin.casefold() or str(base_repo or "").casefold() != upstream.casefold() or head.get("ref") != "main" or base.get("ref") != "main":
        raise GitHubApiError(None, "Selected PR does not match the configured origin/main to upstream/main route")
    head_sha = str(head.get("sha") or "")
    if not head_sha:
        raise GitHubApiError(None, "PR response did not include a head SHA")

    report["pr"] = {
        "number": pr.get("number"),
        "url": pr.get("html_url"),
        "title": pr.get("title"),
        "state": pr.get("state"),
        "draft": bool(pr.get("draft")),
        "head": {"repository": head_repo, "ref": head.get("ref"), "sha": head_sha},
        "base": {"repository": base_repo, "ref": base.get("ref"), "sha": base.get("sha")},
        "mergeable": pr.get("mergeable"),
        "mergeable_state": pr.get("mergeable_state"),
        "merged_at": pr.get("merged_at"),
        "updated_at": pr.get("updated_at"),
    }
    report["pr_status"], report["mergeability"] = pr_lifecycle_status(pr)

    sections: dict[str, list[Any]] = {}
    endpoints = {
        "reviews": f"/repos/{upstream}/pulls/{pr_number}/reviews?per_page=100",
        "review_comments": f"/repos/{upstream}/pulls/{pr_number}/comments?per_page=100",
        "issue_comments": f"/repos/{upstream}/issues/{pr_number}/comments?per_page=100",
    }
    for name, path in endpoints.items():
        try:
            sections[name] = api.pages(path)
        except GitHubApiError as exc:
            sections[name] = []
            report["fetch_errors"].append({"section": name, "status": exc.status, "reason": str(exc)})

    threads: list[dict[str, Any]] = []
    try:
        threads = fetch_review_threads(api, upstream_owner, upstream_name, int(pr_number))
        report["review_threads"] = threads
    except GitHubApiError as exc:
        report["fetch_errors"].append({"section": "review_threads", "status": exc.status, "reason": str(exc)})

    checks: list[dict[str, Any]] = []
    statuses: list[dict[str, Any]] = []
    check_errors: list[str] = []
    for check_repository in (upstream, origin):
        for section, endpoint, collection, target in (
            ("check_runs", "check-runs", "check_runs", checks),
            ("commit_statuses", "statuses", None, statuses),
        ):
            try:
                records = api.pages(
                    f"/repos/{check_repository}/commits/{head_sha}/{endpoint}?per_page=100",
                    collection_key=collection,
                )
                target.extend({**item, "source_repository": check_repository} for item in records)
            except GitHubApiError as exc:
                check_errors.append(str(exc))
                report["fetch_errors"].append({
                    "section": section, "repository": check_repository,
                    "status": exc.status, "reason": str(exc),
                })
    report["checks"] = check_summary(checks, statuses, check_errors)
    report["check_status"] = report["checks"]["status"]
    report["review_summary"] = review_summary(sections["reviews"], head_sha)
    report["review_status"] = report["review_summary"]["status"]
    report["reviews"] = report["review_summary"]["latest_reviews"]
    report["review_events"] = [normalized_review(item) for item in sections["reviews"]]
    report["review_comments"] = [safe_comment(item) for item in sections["review_comments"]]
    report["issue_comments"] = [safe_comment(item) for item in sections["issue_comments"]]

    thread_states: dict[str, str] = {}
    for thread in threads:
        state = "resolved_on_github" if thread.get("resolved") else "untriaged"
        for comment in thread.get("comments", []):
            if comment.get("id") is not None:
                thread_states[str(comment["id"])] = state
    for comment in report["review_comments"]:
        if comment.get("id") is not None and str(comment["id"]) in thread_states:
            comment["state"] = thread_states[str(comment["id"])]

    feedback_ids: set[str] = set()
    for item in report["review_events"]:
        if item.get("body") and str(item.get("state") or "").upper() != "PENDING":
            feedback_ids.add(f"review:{item.get('id')}" if item.get("id") is not None else f"review:{item.get('author')}:{item.get('submitted_at')}")
    for item in [*report["review_comments"], *report["issue_comments"]]:
        if item.get("body") and item.get("state") != "resolved_on_github":
            feedback_ids.add(str(item.get("id") or f"{item.get('url')}:{item.get('created_at')}"))
    for thread in threads:
        if not thread.get("resolved"):
            for item in thread.get("comments", []):
                if item.get("body"):
                    feedback_ids.add(str(item.get("id") or f"{item.get('url')}:{item.get('created_at')}"))
    untriaged = len(feedback_ids)
    feedback_sources = {"reviews", "review_comments", "issue_comments", "review_threads"}
    feedback_incomplete = any(
        isinstance(error, dict) and error.get("section") in feedback_sources
        for error in report["fetch_errors"]
    )
    if untriaged:
        report["feedback_status"] = "needs_triage"
    elif feedback_incomplete:
        report["feedback_status"] = "unknown"
    else:
        report["feedback_status"] = "none"
    report["feedback_completeness"] = "partial" if feedback_incomplete else "complete"
    report["untriaged_feedback_count"] = untriaged
    if report["fetch_errors"]:
        report["evidence_status"] = "incomplete"
    try:
        latest_pr = api.get(f"/repos/{upstream}/pulls/{pr_number}")
        latest_head = (latest_pr.get("head") or {}).get("sha")
        latest_base = (latest_pr.get("base") or {}).get("sha")
        if latest_head != head_sha or latest_base != base.get("sha") or latest_pr.get("updated_at") != pr.get("updated_at"):
            report["fetch_errors"].append({
                "section": "pr_snapshot",
                "reason": "PR head, base, or update timestamp changed while reading feedback and checks; rerun the status query.",
            })
            report["evidence_status"] = "stale"
    except GitHubApiError as exc:
        report["fetch_errors"].append({"section": "pr_snapshot", "status": exc.status, "reason": str(exc)})
        report["evidence_status"] = "incomplete"
    report["checked_at"] = utc_now()
    return report


def feedback_items_from_report(report: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(report, dict):
        raise RuntimeError("PR status report must be a JSON object")
    if report.get("kind") != "pr_status" or report.get("pr_status") in {None, "not_found"}:
        raise RuntimeError("Feedback tracking requires a report for an existing PR")
    pr = report.get("pr") or {}
    if not isinstance(pr, dict):
        raise RuntimeError("PR status report has an invalid PR object")
    head = pr.get("head") or {}
    if not isinstance(head, dict):
        raise RuntimeError("PR status report has an invalid head object")
    for section in ("reviews", "review_events", "review_comments", "issue_comments", "review_threads"):
        if section in report and not isinstance(report[section], list):
            raise RuntimeError(f"PR status report section {section} must be a JSON array")
    items: dict[str, dict[str, Any]] = {}

    for review in report.get("review_events", report.get("reviews", [])):
        if not isinstance(review, dict):
            raise RuntimeError("PR status review entry must be a JSON object")
        body = str(review.get("body") or "")
        state = str(review.get("state") or "").upper()
        if state == "PENDING" or (not body and state != "CHANGES_REQUESTED"):
            continue
        identifier = review.get("id")
        if identifier is None:
            identifier = f"{review.get('author') or 'unknown'}:{review.get('submitted_at') or 'unknown'}"
        key = f"review:{identifier}"
        items[key] = {
            "id": key,
            "source_type": "review",
            "source_id": str(identifier),
            "author": review.get("author"),
            "body": body,
            "url": review.get("url"),
            "commit_sha": review.get("commit_sha"),
            "thread_status": None,
            "thread_outdated": None,
        }

    thread_by_comment: dict[str, dict[str, Any]] = {}
    for thread in report.get("review_threads", []):
        if not isinstance(thread, dict):
            raise RuntimeError("PR status review thread must be a JSON object")
        thread_comments = thread.get("comments", [])
        if not isinstance(thread_comments, list):
            raise RuntimeError("PR status review-thread comments must be a JSON array")
        for comment in thread_comments:
            if not isinstance(comment, dict):
                raise RuntimeError("PR status review comment must be a JSON object")
            if comment.get("id") is not None:
                thread_by_comment[str(comment["id"])] = thread

    for source_type, section in (("review_comment", "review_comments"), ("issue_comment", "issue_comments")):
        for comment in report.get(section, []):
            if not isinstance(comment, dict):
                raise RuntimeError(f"PR status {section} entry must be a JSON object")
            if comment.get("id") is None:
                continue
            identifier = str(comment["id"])
            thread = thread_by_comment.get(identifier)
            key = f"{source_type}:{identifier}"
            items[key] = {
                "id": key,
                "source_type": source_type,
                "source_id": identifier,
                "author": comment.get("author"),
                "body": comment.get("body", ""),
                "url": comment.get("url"),
                "commit_sha": comment.get("commit_sha"),
                "original_commit_sha": comment.get("original_commit_sha"),
                "path": comment.get("path"),
                "line": comment.get("line"),
                "original_line": comment.get("original_line"),
                "thread_id": thread.get("id") if thread else None,
                "thread_status": (
                    "resolved_on_github" if thread.get("resolved") else "unresolved_on_github"
                ) if thread else None,
                "thread_outdated": thread.get("outdated") if thread else None,
            }

    for thread in report.get("review_threads", []):
        for comment in thread.get("comments", []):
            if comment.get("id") is None:
                continue
            identifier = str(comment["id"])
            key = f"review_comment:{identifier}"
            if key in items:
                continue
            items[key] = {
                "id": key,
                "source_type": "review_comment",
                "source_id": identifier,
                "author": comment.get("author"),
                "body": comment.get("body", ""),
                "url": comment.get("url"),
                "commit_sha": comment.get("commit_sha"),
                "original_commit_sha": comment.get("original_commit_sha"),
                "path": thread.get("path"),
                "line": thread.get("line"),
                "original_line": comment.get("original_line"),
                "thread_id": thread.get("id"),
                "thread_status": "resolved_on_github" if thread.get("resolved") else "unresolved_on_github",
                "thread_outdated": thread.get("outdated"),
            }

    return list(items.values())


def sync_feedback_tracker(report_path: str, state_path: str) -> dict[str, Any]:
    try:
        report = json.loads(Path(report_path).expanduser().read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot read PR status report: {exc}") from exc
    if not isinstance(report, dict):
        raise RuntimeError("PR status report must be a JSON object")
    if report.get("evidence_status") != "current" or report.get("fetch_errors"):
        raise RuntimeError("Feedback tracker needs a complete, current PR status report")
    checked_at = report.get("checked_at")
    try:
        source_time = dt.datetime.fromisoformat(str(checked_at).replace("Z", "+00:00"))
    except ValueError as exc:
        raise RuntimeError("PR status report needs a valid checked_at timestamp") from exc
    if source_time.tzinfo is None:
        raise RuntimeError("PR status report checked_at must include a timezone")
    items = feedback_items_from_report(report)
    pr = report.get("pr") or {}
    route = report.get("repository") or {}
    if not isinstance(pr, dict) or not isinstance(route, dict):
        raise RuntimeError("PR status report has invalid repository or PR data")
    identity = {"origin": route.get("origin"), "upstream": route.get("upstream"), "url": pr.get("url")}
    if not all(isinstance(value, str) and value for value in identity.values()):
        raise RuntimeError("PR status report is missing the repository route or PR URL")
    head = pr.get("head") or {}
    if not isinstance(head, dict) or not isinstance(head.get("sha"), str) or not re.fullmatch(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})", head["sha"]):
        raise RuntimeError("PR status report is missing a valid head SHA")
    path = Path(state_path).expanduser()

    if path.exists():
        try:
            tracker = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Cannot read feedback tracker: {exc}") from exc
        if not isinstance(tracker, dict) or tracker.get("schema") != "yeying.github.feedback-tracker.v1":
            raise RuntimeError("Feedback tracker has an unsupported schema")
        current_identity = tracker.get("identity") or {}
        if not isinstance(current_identity, dict):
            raise RuntimeError("Feedback tracker has an invalid PR identity")
        if any(current_identity.get(key) != value for key, value in identity.items()):
            raise RuntimeError("Feedback tracker belongs to a different PR route")
        if tracker.get("source_checked_at"):
            try:
                previous_time = dt.datetime.fromisoformat(str(tracker["source_checked_at"]).replace("Z", "+00:00"))
                if source_time < previous_time:
                    raise RuntimeError("PR status report is older than the latest tracker snapshot")
            except (ValueError, TypeError) as exc:
                raise RuntimeError("Feedback tracker has an invalid source timestamp") from exc
    else:
        tracker = {
            "schema": "yeying.github.feedback-tracker.v1",
            "identity": identity,
            "items": {},
            "snapshots": [],
        }

    tracked = tracker.setdefault("items", {})
    if not isinstance(tracked, dict):
        raise RuntimeError("Feedback tracker items must be a JSON object")
    for entry in tracked.values():
        if not isinstance(entry, dict):
            raise RuntimeError("Feedback tracker item must be a JSON object")
        if not isinstance(entry.get("history", []), list):
            raise RuntimeError("Feedback tracker item history must be a JSON array")
        entry["present_in_latest_snapshot"] = False
    for incoming in items:
        key = incoming["id"]
        previous = tracked.get(key)
        source_resolved = incoming.get("thread_status") == "resolved_on_github"
        now = report.get("checked_at") or utc_now()
        if previous is None:
            status = "resolved" if source_resolved else "untriaged"
            history = [{
                "at": now,
                "from": None,
                "to": status,
                "by": "github-review-sync",
                "reason": "GitHub review thread is resolved." if source_resolved else "New feedback observed from GitHub.",
            }]
            entry = {**incoming, "status": status, "status_source": "github_thread" if source_resolved else "tracker", "history": history}
            tracked[key] = entry
        else:
            entry = previous
            old_status = entry.get("status", "untriaged")
            old_source = entry.get("status_source")
            entry.update(incoming)
            entry["status"] = old_status
            entry["status_source"] = old_source or "tracker"
            entry.setdefault("history", [])
            if source_resolved and old_status != "resolved":
                entry["status"] = "resolved"
                entry["status_source"] = "github_thread"
                entry["history"].append({
                    "at": now,
                    "from": old_status,
                    "to": "resolved",
                    "by": "github-review-sync",
                    "reason": "GitHub review thread is resolved.",
                })
            elif not source_resolved and old_status == "resolved" and old_source == "github_thread":
                entry["status"] = "untriaged"
                entry["status_source"] = "tracker"
                entry["history"].append({
                    "at": now,
                    "from": "resolved",
                    "to": "untriaged",
                    "by": "github-review-sync",
                    "reason": "GitHub review thread is open again.",
                })
        entry["present_in_latest_snapshot"] = True
        entry["last_seen_at"] = now
        entry["last_seen_head_sha"] = (pr.get("head") or {}).get("sha")

    tracker["identity"] = identity
    tracker["head_sha"] = head["sha"]
    tracker["source_checked_at"] = checked_at
    tracker["updated_at"] = utc_now()
    snapshots = tracker.setdefault("snapshots", [])
    if not isinstance(snapshots, list):
        raise RuntimeError("Feedback tracker snapshots must be a JSON array")
    snapshots.append({
        "checked_at": report.get("checked_at"),
        "head_sha": tracker["head_sha"],
        "item_count": len(items),
        "feedback_status": report.get("feedback_status"),
    })
    write_private_json(tracker, path)
    return tracker


def update_feedback_tracker(
    state_path: str,
    item_id: str,
    status: str,
    reason: str,
    actor: str,
    fix_commit: str | None,
) -> dict[str, Any]:
    if status not in FEEDBACK_STATUSES:
        raise RuntimeError(f"Unsupported feedback status: {status}")
    if not reason.strip():
        raise RuntimeError("A reason is required for every feedback status update")
    if status == "addressed_pending_review" and not fix_commit:
        raise RuntimeError("addressed_pending_review requires --fix-commit")
    if fix_commit and not re.fullmatch(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})", fix_commit):
        raise RuntimeError("--fix-commit must be a full hexadecimal Git commit SHA")
    path = Path(state_path).expanduser()
    try:
        tracker = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot read feedback tracker: {exc}") from exc
    if not isinstance(tracker, dict) or tracker.get("schema") != "yeying.github.feedback-tracker.v1":
        raise RuntimeError("Feedback tracker has an unsupported schema")
    tracked = tracker.get("items") or {}
    if not isinstance(tracked, dict):
        raise RuntimeError("Feedback tracker items must be a JSON object")
    item = tracked.get(item_id)
    if item is None:
        raise RuntimeError(f"Feedback item does not exist: {item_id}")
    if not isinstance(item, dict):
        raise RuntimeError("Feedback tracker item must be a JSON object")
    previous = item.get("status", "untriaged")
    item["status"] = status
    item["status_source"] = "tracker"
    item["reason"] = reason.strip()
    item["updated_by"] = actor.strip() or "local reviewer"
    if fix_commit:
        item["fix_commit_sha"] = fix_commit.lower()
    history = item.setdefault("history", [])
    if not isinstance(history, list):
        raise RuntimeError("Feedback tracker item history must be a JSON array")
    history.append({
        "at": utc_now(),
        "from": previous,
        "to": status,
        "by": item["updated_by"],
        "reason": reason.strip(),
        "fix_commit_sha": fix_commit.lower() if fix_commit else None,
        "head_sha": tracker.get("head_sha"),
    })
    tracker["updated_at"] = utc_now()
    write_private_json(tracker, path)
    return tracker


def write_private_json(data: dict[str, Any], path: Path) -> None:
    rendered = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass


def write_report(report: dict[str, Any], output: str | None) -> None:
    if output:
        write_private_json(report, Path(output).expanduser())
    human_summary(report)


def human_summary(report: dict[str, Any]) -> None:
    if report.get("kind") == "preflight":
        print(f"preflight={report.get('preflight_status')} evidence={report.get('evidence_status')} code_review={report.get('code_review_status')}")
        if report.get("repository"):
            print(f"route={report['repository'].get('origin')} -> {report['repository'].get('upstream')}")
        if report.get("head"):
            print(f"head={report['head'].get('sha')} files={len(report.get('changed_files', []))} commits={len(report.get('commits', []))}")
        print("Review the complete diff before recording a code-review conclusion.")
        for error in report.get("errors", []):
            print(f"error={error}")
        return
    print(f"pr={report.get('pr_status')} evidence={report.get('evidence_status')} review={report.get('review_status', 'unknown')} feedback={report.get('feedback_status')} checks={report.get('check_status')} mergeability={report.get('mergeability')}")
    if report.get("pr"):
        print(f"url={report['pr'].get('url')} head={report['pr']['head'].get('sha')}")
    print(f"untriaged_feedback={report.get('untriaged_feedback_count', 0)}")
    for error in report.get("fetch_errors", []):
        print(f"incomplete={error}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    preflight = subparsers.add_parser("preflight", help="Collect current local review evidence without changing Git state.")
    preflight.add_argument("--output", help="Write the JSON report with owner-only permissions.")
    pr_status = subparsers.add_parser("pr-status", help="Read PR reviews, comments, threads, and checks without writing GitHub state.")
    pr_status.add_argument("--config")
    pr_status.add_argument("--number", type=int, help="Read a specific PR after validating its fork route.")
    pr_status.add_argument("--output", help="Write the JSON report with owner-only permissions.")
    feedback_sync = subparsers.add_parser("feedback-sync", help="Update the local feedback tracker from a complete PR status report.")
    feedback_sync.add_argument("--report", required=True, help="JSON report produced by pr-status.")
    feedback_sync.add_argument("--state", required=True, help="Private local tracker JSON path.")
    feedback_update = subparsers.add_parser("feedback-update", help="Record a local decision for one tracked feedback item.")
    feedback_update.add_argument("--state", required=True, help="Private local tracker JSON path.")
    feedback_update.add_argument("--id", required=True, help="Feedback item id from the tracker.")
    feedback_update.add_argument("--status", required=True, choices=sorted(FEEDBACK_STATUSES))
    feedback_update.add_argument("--reason", required=True, help="Decision evidence or reason.")
    feedback_update.add_argument("--actor", default="local reviewer")
    feedback_update.add_argument("--fix-commit", help="Full commit SHA for addressed_pending_review.")
    args = parser.parse_args()

    try:
        if args.command == "preflight":
            report = preflight_report()
            if args.output:
                write_report(report, args.output)
            else:
                human_summary(report)
            return 0 if report.get("preflight_status") == "evidence_ready" else 2
        if args.command == "feedback-sync":
            tracker = sync_feedback_tracker(args.report, args.state)
            print(f"feedback_tracker=updated head={tracker.get('head_sha')} items={len(tracker.get('items', {}))}")
            return 0
        if args.command == "feedback-update":
            tracker = update_feedback_tracker(
                args.state,
                args.id,
                args.status,
                args.reason,
                args.actor,
                args.fix_commit,
            )
            print(f"feedback_tracker=updated id={args.id} status={tracker['items'][args.id]['status']}")
            return 0
        if args.number is not None and args.number < 1:
            raise RuntimeError("PR number must be a positive integer")
        report = pr_status_report(args.config, args.number)
        if args.output:
            write_report(report, args.output)
        else:
            human_summary(report)
        if report.get("pr_status") == "not_found":
            return 1
        return 2 if report.get("evidence_status") != "current" else 0
    except (ConfigError, GitHubApiError, RuntimeError, UnicodeDecodeError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
