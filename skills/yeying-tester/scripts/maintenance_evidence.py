"""Build attributable, bounded work items from Tester read-only evidence."""

from __future__ import annotations

import csv
import hashlib
import io
import json
from pathlib import Path
import re
import time
from urllib.error import HTTPError
from urllib.parse import quote

import tester


SLUG = re.compile(r"[a-z][a-z0-9-]*")
RUN = re.compile(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}[+-]\d{4}")
CASE_ID = re.compile(r"\b[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-\d{3}\b")
ATTENTION = {"unexpected", "flaky", "expected-failure", "flaky-expected-failure", "skipped", "interrupted", "not-run"}
SENSITIVE = (
    re.compile(r"(?i)\bBearer\s+[^\s\"'<>]+"),
    re.compile(r"\b(?:yt_|sk-|gh[pousr]_|github_pat_|yyak_|yysk_)[A-Za-z0-9_-]{12,}"),
    re.compile(r"\b0x[a-fA-F0-9]{64}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"),
    re.compile(r"https://(?:open\.feishu\.cn/open-apis/bot/v2/hook|oapi\.dingtalk\.com/robot/send)[^\s\"'<>]*"),
    re.compile(r"(?i)(?:postgres(?:ql)?|mysql|redis)://[^\s\"'<>]+"),
    re.compile(r"(?i)(?:api[_-]?key|password|secret|access[_-]?token|authorization)\s*[:=]\s*[^\s,\"'<>]+"),
    re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"),
    re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
)


def sanitize(value, secrets=()):
    """Preserve structure and source locations while withholding credential-shaped text."""
    if isinstance(value, dict):
        return {str(key): sanitize(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [sanitize(item, secrets) for item in value]
    if not isinstance(value, str):
        return value
    for secret in sorted((item for item in secrets if len(item) >= 8), key=len, reverse=True):
        value = value.replace(secret, "[REDACTED]")
    for pattern in SENSITIVE:
        value = pattern.sub("[REDACTED]", value)
    return value.replace("\x00", "")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def local_published_failures(root, project, scope, run):
    """Compatibility for servers without /failures, using their sanitized public exports."""
    unavailable = {"available": False, "source": "published-sanitized-csv", "items": [], "truncated": False}
    if not root or not SLUG.fullmatch(project) or scope not in (project, "__full__") or not RUN.fullmatch(run):
        return unavailable
    root = Path(root).resolve()
    relative = Path("runs") / run if scope == "__full__" else Path("projects") / project / "runs" / run
    path = root / relative / "errors" / (project + ".csv")
    current = path
    while current != root:
        if current.is_symlink():
            return unavailable
        current = current.parent
    try:
        if not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
            return unavailable
        with path.open("rb") as stream:
            raw = stream.read(2 * 1024 * 1024 + 1)
        if len(raw) > 2 * 1024 * 1024:
            return unavailable
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
        if reader.fieldnames != ["项目", "失败用例", "测试文件", "错误摘要", "错误堆栈"]:
            return unavailable
        items, truncated = [], False
        for row in reader:
            file = row.get("测试文件") or ""
            if row.get("项目") != project or not re.fullmatch(r"products/" + project + r"/tests/[\w./-]+\.spec\.ts", file):
                continue
            if ".." in Path(file).parts:
                continue
            if len(items) == 100:
                truncated = True
                break
            title, message, stack = (row.get(key) or "" for key in ("失败用例", "错误摘要", "错误堆栈"))
            truncated = truncated or any(len(item) > 8000 for item in (title, message, stack))
            items.append({"case_ids": sorted(set(CASE_ID.findall(title))), "title": title[:8000],
                          "file": file, "message": message[:8000], "stack": stack[:8000]})
        return {"available": True, "source": "published-sanitized-csv", "items": items, "truncated": truncated}
    except (OSError, UnicodeError, csv.Error, ValueError, TypeError):
        return unavailable


def catalog_cases(project):
    return [case for module in (project.get("catalog") or {}).get("modules", [])
            for case in module.get("cases", [])]


def coverage_observations(project, detail):
    """Counts identify review candidates, without equating static matches with coverage."""
    documented = {case["id"] for case in catalog_cases(project)}
    observed = {case_id for case in (detail or {}).get("cases", []) for case_id in case.get("case_ids", [])}
    return {
        "documented_case_count": len(documented),
        "observed_case_id_count": len(observed),
        "documented_not_observed": sorted(documented - observed),
        "observed_not_documented": sorted(observed - documented),
        "unmapped_executions": sum(not case.get("case_ids") for case in (detail or {}).get("cases", [])),
        "meaning": "Mapping differences are review candidates. Missing execution is not proof of missing implementation.",
    }


def preflight_service(root, project, latest):
    """Extract only a known service identifier, never forward private log lines."""
    if not root or not latest or latest.get("stage") != "preflight-services":
        return None
    run, scope = latest.get("run", ""), latest.get("scope")
    if not RUN.fullmatch(run) or not SLUG.fullmatch(project) or scope not in (project, "__full__"):
        return None
    base = Path(root)
    directory = base if scope == "__full__" else base / "projects" / project
    log = directory / run / "test.log"
    try:
        if log.resolve() != log.absolute() or not log.is_file():
            return None
        with log.open("rb") as stream:
            stream.seek(max(0, log.stat().st_size - 8192))
            tail = stream.read(8192).decode(errors="replace")
    except (OSError, RuntimeError):
        return None
    matches = re.findall(r"^Local-source service manager failed: [^\n]*; see [^\n]*/logs/([a-z][a-z0-9-]*)\.log\s*$",
                         tail, re.MULTILINE)
    return matches[-1] if matches else None


class Collector:
    def __init__(self, config, api=None, remaining=None):
        self.config = config
        self.api = api or (lambda path, query=None: tester.get(
            path, query, config["tester_config"], timeout=min(45, remaining()) if remaining else 45))

    def collect(self, project_filter=None):
        overview = self.api("overview")
        selected = project_filter or sorted(self.config["projects"])
        unknown = set(selected) - set(overview.get("projects", {}))
        if unknown:
            raise ValueError("Configured projects are absent from Tester overview: " + ", ".join(sorted(unknown)))
        packet = {"collected_at": time.time(), "overview": overview, "projects": {}}
        for name in selected:
            path = "projects/" + name
            definition = self.api(path)
            history = self.api(path + "/runs", {"limit": self.config["limits"]["history_limit"]})
            records = history.get("runs", [])
            latest = self.detail(path, records[0]) if records else None
            previous = next((record for record in records if record.get("counts") is not None), None)
            executed = latest if latest and latest.get("cases") else self.detail(path, previous) if previous else None
            failures = {"available": False, "source": "unavailable", "items": [], "truncated": False}
            # A failed startup must not erase the last case-level diagnostics.
            if executed and executed.get("cases"):
                suffix = "/runs/" + executed["scope"] + "/" + quote(executed["run"], safe="") + "/failures"
                try:
                    failures = self.api(path + suffix)
                except HTTPError as error:
                    if error.code != 404:
                        raise
                    failures = local_published_failures(self.config.get("published_report_root"), name,
                                                        executed["scope"], executed["run"])
                failures = {**failures, "scope": executed["scope"], "run": executed["run"]}
            packet["projects"][name] = {
                "definition": definition, "history": history, "latest": latest,
                "last_executed": executed, "failures": failures,
                "preflight_service": preflight_service(self.config.get("private_report_root"), name, latest),
                "coverage": coverage_observations(definition, executed),
            }
        _, token = tester.connection_settings(self.config["tester_config"])
        return sanitize(packet, (token,))

    def detail(self, path, record):
        if record is None:
            return None
        return self.api(path + "/runs/" + record["scope"] + "/" + quote(record["run"], safe=""))


def is_terminal(record):
    return record is not None and record.get("stage") != "running"


def attention(record):
    if not is_terminal(record):
        return False
    counts = record.get("counts")
    if counts is not None:
        return any(counts.get(outcome, 0) for outcome in ATTENTION)
    return record.get("stage") != "published" or record.get("summary_status") == "failed"


def select_work(packet, state, config, now=None):
    now = time.time() if now is None else now
    candidates = []
    for name, value in sorted(packet["projects"].items()):
        latest = value["latest"]
        if not attention(latest):
            continue
        blocked = latest.get("counts") is None
        cases = [{key: case.get(key) for key in ("id", "case_ids", "file", "outcome")}
                 for case in latest.get("cases", []) if case.get("outcome") in ATTENTION]
        shared = blocked and latest["scope"] == "__full__"
        config_snapshot = latest.get("config", {})
        identity = {"project": "__full__" if blocked and latest["scope"] == "__full__" else name,
                    "mode": latest.get("mode"), "stage": latest.get("stage"), "cases": cases,
                    "tester_commit": config_snapshot.get("tester_commit"),
                    "source_commits": config_snapshot.get("source_commits", {}),
                    "failure_messages": [item.get("message") for item in value["failures"].get("items", [])]}
        if blocked:
            identity["run"] = latest["run"]
        if shared:
            # Project-specific historical failures do not identify this startup.
            identity = {"scope": "__full__", "stage": latest["stage"], "run": latest["run"]}
        fingerprint = digest(identity)
        prior = state.get("work", {}).get(fingerprint, {})
        cooldown = config["limits"]["pr_recheck_seconds"] if prior.get("status") == "published" else config["limits"]["retry_seconds"]
        if prior and now - prior.get("checked_at", 0) < cooldown:
            continue
        candidates.append({"kind": "failure", "project": name, "fingerprint": fingerprint,
                           "initial_classification": "environment" if blocked else "unresolved",
                           "evidence": value})
    # The same full-suite preflight failure is one investigation, shared by all selected products.
    def owns_failure(item):
        service = item["evidence"].get("preflight_service") or ""
        return service == item["project"] or service.startswith(item["project"] + "-")

    # Prefer the failing service owner over alphabetical project order.
    candidates = list({item["fingerprint"]: item for item in sorted(reversed(candidates), key=owns_failure)}.values())
    candidates.sort(key=lambda item: (item["initial_classification"] != "environment",
                                      state.get("work", {}).get(item["fingerprint"], {}).get("checked_at", 0),
                                      item["project"]))
    selected = candidates[:config["limits"]["failure_projects_per_run"]]
    selected_projects = {item["project"] for item in selected}
    coverage = []
    for name, value in packet["projects"].items():
        previous = state.get("coverage", {}).get(name, {})
        if now - previous.get("checked_at", 0) < config["limits"]["coverage_interval_seconds"]:
            continue
        fingerprint = digest({"kind": "coverage", "project": name,
                              "catalog": value["definition"].get("catalog"),
                              "configuration": value["definition"].get("configuration"),
                              "window": int(now // config["limits"]["coverage_interval_seconds"])})
        attempted = state.get("work", {}).get(fingerprint, {})
        if attempted and now - attempted.get("checked_at", 0) < config["limits"]["retry_seconds"]:
            continue
        coverage.append((previous.get("checked_at", 0), name, value, fingerprint))
    if coverage:
        _, name, value, fingerprint = min(coverage, key=lambda item: (item[0], item[1]))
        if name in selected_projects:
            next(item for item in selected if item["project"] == name)["review_coverage"] = True
        else:
            selected.append({"kind": "coverage", "project": name, "fingerprint": fingerprint,
                             "initial_classification": "coverage", "review_coverage": True, "evidence": value})
    return selected
