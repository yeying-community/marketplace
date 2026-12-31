#!/usr/bin/env python3
"""Validate YeYing Developer evidence without contacting Project or GitHub."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

SHA_RE = re.compile(r"^[0-9a-f]{40}$", re.IGNORECASE)
VALID_TEST_KINDS = {"unit", "integration", "smoke", "e2e", "static", "security", "manual"}
VALID_RESULT_STATES = {"passed", "failed", "skipped", "blocked", "flaky"}


class QualityError(ValueError):
    """A submitted evidence document does not satisfy the quality contract."""


def read_object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise QualityError(f"invalid JSON object: {path}") from exc
    if not isinstance(value, dict):
        raise QualityError(f"JSON root must be an object: {path}")
    return value


def text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise QualityError(f"{field} must be a non-empty string")
    return value.strip()


def nonempty_list(value: Any, field: str) -> list[Any]:
    if not isinstance(value, list) or not value:
        raise QualityError(f"{field} must be a non-empty array")
    return value


def criterion_ids(criteria: list[Any]) -> set[str]:
    result: set[str] = set()
    for index, item in enumerate(criteria, 1):
        if isinstance(item, str):
            criterion_id = f"AC-{index:03d}"
            text(item, f"acceptance_criteria[{index - 1}]")
        elif isinstance(item, dict):
            criterion_id = text(item.get("id"), f"acceptance_criteria[{index - 1}].id")
            text(item.get("description"), f"acceptance_criteria[{index - 1}].description")
        else:
            raise QualityError(f"acceptance_criteria[{index - 1}] must be a string or object")
        if criterion_id in result:
            raise QualityError(f"duplicate acceptance criterion ID: {criterion_id}")
        result.add(criterion_id)
    return result


def design_scope(value: dict) -> dict:
    scripts = Path(__file__).resolve().parents[2] / "yeying-project" / "scripts"
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    try:
        import project_design_gate as gate
        return gate.scope_by_repo(value.get("design_scope"))
    except (ImportError, RuntimeError) as exc:
        raise QualityError(f"design_scope: {exc}") from exc


def validate_design(value: dict) -> dict:
    scope = design_scope(value)
    import project_design_gate as gate
    records = nonempty_list(value.get("design_pull_requests"), "design_pull_requests")
    seen = set()
    for data in records:
        if not isinstance(data, dict):
            raise QualityError("invalid design pull request")
        repo = text(data.get("repository"), "repository")
        if repo not in scope or repo in seen:
            raise QualityError(f"unexpected or duplicate design PR for {repo}")
        try:
            gate.validate_design(data, scope[repo])
        except gate.ProjectApiError as exc:
            raise QualityError(str(exc)) from exc
        seen.add(repo)
    if seen != set(scope):
        raise QualityError("missing design PR for " + ", ".join(sorted(set(scope) - seen)))
    return {"repositories": sorted(seen), "online_verified": False}


def validate_solution(value: dict[str, Any]) -> dict[str, Any]:
    design_scope(value)
    for field in ("summary", "recommendation"):
        text(value.get(field), field)
    options = nonempty_list(value.get("options"), "options")
    comparison = nonempty_list(value.get("comparison"), "comparison")
    criteria = nonempty_list(value.get("acceptance_criteria"), "acceptance_criteria")
    plan = nonempty_list(value.get("test_plan"), "test_plan")
    if len(options) < 2:
        raise QualityError("options must compare at least two feasible choices")
    option_names: set[str] = set()
    for index, option in enumerate(options):
        if isinstance(option, str):
            option_name = text(option, f"options[{index}]")
        elif isinstance(option, dict):
            option_name = text(option.get("name"), f"options[{index}].name")
            text(option.get("tradeoffs") or option.get("description"), f"options[{index}].tradeoffs")
        else:
            raise QualityError(f"options[{index}] must be a string or object")
        if option_name in option_names:
            raise QualityError(f"duplicate solution option: {option_name}")
        option_names.add(option_name)
    comparison_names: set[str] = set()
    comparison_count = 0
    for index, item in enumerate(comparison):
        if not isinstance(item, dict):
            raise QualityError(f"comparison[{index}] must be an object")
        comparison_count += 1
        comparison_names.add(text(item.get("option") or item.get("name"), f"comparison[{index}].option"))
        text(item.get("reason") or item.get("tradeoffs"), f"comparison[{index}].reason")
    if comparison_names != option_names or comparison_count != len(option_names):
        raise QualityError("comparison entries must name every option exactly once")
    accepted = criterion_ids(criteria)
    covered: set[str] = set()
    test_ids: set[str] = set()
    for index, item in enumerate(plan):
        if not isinstance(item, dict):
            raise QualityError(f"test_plan[{index}] must be an object")
        test_id = text(item.get("id"), f"test_plan[{index}].id")
        if test_id in test_ids:
            raise QualityError(f"duplicate test plan ID: {test_id}")
        test_ids.add(test_id)
        kind = text(item.get("kind"), f"test_plan[{index}].kind").lower()
        if kind not in VALID_TEST_KINDS:
            raise QualityError(f"test_plan[{index}].kind is unsupported: {kind}")
        refs = item.get("acceptance_criteria")
        refs = [refs] if isinstance(refs, str) else nonempty_list(refs, f"test_plan[{index}].acceptance_criteria")
        for ref in refs:
            covered.add(text(ref, f"test_plan[{index}].acceptance_criteria"))
        command = item.get("command")
        has_command = ((isinstance(command, str) and bool(command.strip())) or
                       (isinstance(command, list) and bool(command) and
                        all(isinstance(part, str) and part for part in command)))
        if not (has_command or any(isinstance(item.get(key), str) and item[key].strip()
                                  for key in ("case_id", "location"))):
            raise QualityError(f"test_plan[{index}] needs command, case_id, or location")
        if kind == "e2e":
            text(item.get("case_id"), f"test_plan[{index}].case_id")
            text(item.get("repository"), f"test_plan[{index}].repository")
        text(item.get("expected"), f"test_plan[{index}].expected")
    unknown = covered - accepted
    missing = accepted - covered
    if unknown:
        raise QualityError("test_plan references unknown acceptance criteria: " + ", ".join(sorted(unknown)))
    if missing:
        raise QualityError("acceptance criteria without a test plan: " + ", ".join(sorted(missing)))
    return {"acceptance_criteria": sorted(accepted), "test_count": len(plan)}


def validate_verification(value: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(value.get("passed"), bool):
        raise QualityError("passed must be a boolean")
    fresh_at = text(value.get("fresh_at"), "fresh_at")
    try:
        parsed_fresh_at = dt.datetime.fromisoformat(fresh_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise QualityError("fresh_at must be an ISO-8601 timestamp") from exc
    if parsed_fresh_at.tzinfo is None:
        raise QualityError("fresh_at must include a timezone")
    text(value.get("environment"), "environment")
    revisions = value.get("source_revisions")
    if not isinstance(revisions, dict) or not revisions:
        raise QualityError("source_revisions must map each verified repository to its full commit SHA")
    for repository, sha in revisions.items():
        if not isinstance(repository, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
            raise QualityError(f"invalid repository name in source_revisions: {repository}")
        if not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
            raise QualityError(f"source_revisions.{repository} must be a full commit SHA")
    commands = nonempty_list(value.get("commands"), "commands")
    results = nonempty_list(value.get("results"), "results")
    command_ids: set[str] = set()
    failures: list[str] = []
    seen_results: set[str] = set()
    criteria_by_result: dict[str, set[str]] = {}
    for index, command in enumerate(commands):
        if not isinstance(command, dict):
            raise QualityError(f"commands[{index}] must be an object")
        command_id = text(command.get("id"), f"commands[{index}].id")
        argv = command.get("argv") or command.get("command")
        if not argv:
            raise QualityError(f"commands[{index}] needs argv or command")
        if isinstance(argv, str) and not argv.strip():
            raise QualityError(f"commands[{index}].command must be non-empty")
        if not isinstance(argv, (str, list)):
            raise QualityError(f"commands[{index}] command must be a string or argv array")
        if isinstance(argv, list) and not all(isinstance(part, str) and part for part in argv):
            raise QualityError(f"commands[{index}].argv must contain non-empty strings")
        if isinstance(argv, list) and not argv:
            raise QualityError(f"commands[{index}].argv must not be empty")
        if command_id in command_ids:
            raise QualityError(f"duplicate verification command ID: {command_id}")
        command_ids.add(command_id)
    for index, result in enumerate(results):
        if not isinstance(result, dict):
            raise QualityError(f"results[{index}] must be an object")
        result_id = text(result.get("id"), f"results[{index}].id")
        state = text(result.get("status"), f"results[{index}].status").lower()
        if result_id not in command_ids:
            raise QualityError(f"results[{index}] references unknown command: {result_id}")
        if state not in VALID_RESULT_STATES:
            raise QualityError(f"results[{index}].status is unsupported: {state}")
        if type(result.get("exit_code")) is not int:
            raise QualityError(f"results[{index}].exit_code must be an integer")
        if result_id in seen_results:
            raise QualityError(f"duplicate result for command: {result_id}")
        seen_results.add(result_id)
        result_criteria = result.get("acceptance_criteria", [])
        if isinstance(result_criteria, str):
            result_criteria = [result_criteria]
        if not isinstance(result_criteria, list) or any(not isinstance(item, str) or not item.strip() for item in result_criteria):
            raise QualityError(f"results[{index}].acceptance_criteria must be an array of criterion IDs")
        criteria_by_result[result_id] = {item.strip() for item in result_criteria}
        if state != "passed" or result["exit_code"] != 0:
            failures.append(f"{result_id}:{state}:{result['exit_code']}")
    missing_results = command_ids - seen_results
    if missing_results:
        raise QualityError("verification results are missing commands: " + ", ".join(sorted(missing_results)))
    covered = value.get("acceptance_criteria")
    covered_ids = set()
    if covered is not None:
        covered_ids = {text(item, "acceptance_criteria") for item in nonempty_list(covered, "acceptance_criteria")}
    if value["passed"] and failures:
        raise QualityError("passed=true requires every command to pass: " + ", ".join(failures))
    if value["passed"] and not covered_ids:
        raise QualityError("passed=true requires acceptance_criteria coverage")
    if value["passed"] and value.get("flaky") is True:
        raise QualityError("flaky evidence cannot be marked passed")
    observed_criteria = set().union(*criteria_by_result.values()) if criteria_by_result else set()
    if value["passed"] and observed_criteria != covered_ids:
        missing = covered_ids - observed_criteria
        unknown = observed_criteria - covered_ids
        detail = []
        if missing:
            detail.append("unverified=" + ",".join(sorted(missing)))
        if unknown:
            detail.append("unknown=" + ",".join(sorted(unknown)))
        raise QualityError("verification results do not cover the acceptance criteria: " + " ".join(detail))
    return {"passed": value["passed"], "commands": len(commands), "failures": failures,
            "source_revisions": revisions, "acceptance_criteria": sorted(covered_ids)}


def validate_pr(value: dict[str, Any]) -> dict[str, Any]:
    repository = text(value.get("repository"), "repository")
    branch = text(value.get("branch"), "branch")
    commit_sha = text(value.get("commit_sha"), "commit_sha")
    url = text(value.get("url"), "url")
    if not SHA_RE.fullmatch(commit_sha):
        raise QualityError("commit_sha must be a full 40-character hexadecimal SHA")
    verification_sha = text(value.get("verification_commit_sha"), "verification_commit_sha")
    if not SHA_RE.fullmatch(verification_sha):
        raise QualityError("verification_commit_sha must be a full 40-character hexadecimal SHA")
    if commit_sha.lower() != verification_sha.lower():
        raise QualityError("delivered commit must exactly match the commit verified by the recorded checks")
    if branch != "main":
        raise QualityError("YeYing GitHub delivery requires branch=main")
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.netloc.lower() != "github.com" or not re.search(r"/pull/\d+$", parsed.path):
        raise QualityError("url must be an https://github.com/<owner>/<repo>/pull/<number> URL")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise QualityError("repository must use owner/name form")
    segments = parsed.path.strip("/").split("/")
    if len(segments) != 4 or "/".join(segments[:2]).lower() != repository.lower() or segments[2] != "pull":
        raise QualityError("pull request URL must match the recorded repository")
    number = value.get("number")
    if type(number) is not int or number < 1 or segments[3] != str(number):
        raise QualityError("number must match the positive pull request number in the URL")
    state = text(value.get("state"), "state").lower()
    ci_status = text(value.get("ci_status"), "ci_status").lower()
    review_status = text(value.get("review_status"), "review_status").lower()
    if state not in {"open", "draft", "closed", "merged"}:
        raise QualityError("state must describe the observed pull request state")
    if ci_status not in {"passed", "pending", "failed", "unknown"}:
        raise QualityError("ci_status must be passed, pending, failed, or unknown")
    if review_status not in {"approved", "changes_requested", "pending", "unknown"}:
        raise QualityError("review_status must be approved, changes_requested, pending, or unknown")
    return {"repository": repository, "branch": branch, "commit_sha": commit_sha,
            "verification_commit_sha": verification_sha, "url": url,
            "number": number, "state": state, "ci_status": ci_status, "review_status": review_status}


def doctor(args: argparse.Namespace) -> dict[str, Any]:
    checks: dict[str, str] = {}
    project = Path(args.project_skill).expanduser()
    github = Path(args.github_skill).expanduser()
    checks["project_lifecycle"] = "ready" if (project / "scripts/project_lifecycle.py").is_file() else "missing"
    checks["design_gate"] = "ready" if (project / "scripts/project_design_gate.py").is_file() else "missing"
    checks["github_review"] = "ready" if (github / "scripts/github_review.py").is_file() else "missing"
    checks["project_api"] = "ready" if (project / "scripts/project_api.py").is_file() else "missing"
    checks["execution_archive"] = "ready" if (project / "scripts/project_execution_archive.py").is_file() else "missing"
    checks["github_delivery"] = "ready" if (github / "scripts/github_delivery.py").is_file() else "missing"
    if args.tester:
        tester = Path(args.tester).expanduser()
        checks["tester"] = "ready" if tester.is_dir() else "missing"
    checks["git"] = "ready" if shutil.which("git") else "missing"
    problems = [name for name, status in checks.items() if status == "missing"]
    return {"status": "blocked" if problems else "ready", "checks": checks, "problems": problems}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("solution", "design", "verification", "pr"):
        command = sub.add_parser(name)
        command.add_argument("--file", type=Path, required=True)
    check = sub.add_parser("doctor")
    check.add_argument("--project-skill", default=str(Path(__file__).resolve().parents[2] / "yeying-project"))
    check.add_argument("--github-skill", default=str(Path(__file__).resolve().parents[2] / "yeying-github"))
    check.add_argument("--tester")
    args = parser.parse_args(argv)
    try:
        if args.command == "solution":
            result = validate_solution(read_object(args.file))
        elif args.command == "design":
            result = validate_design(read_object(args.file))
        elif args.command == "verification":
            result = validate_verification(read_object(args.file))
        elif args.command == "pr":
            result = validate_pr(read_object(args.file))
        else:
            result = doctor(args)
        print(json.dumps({"status": "ready", **result}, ensure_ascii=False, indent=2))
        return 0
    except (OSError, QualityError) as exc:
        print(json.dumps({"status": "blocked", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
