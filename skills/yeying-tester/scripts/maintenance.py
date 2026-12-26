#!/usr/bin/env python3
"""Run one bounded Tester investigation, coverage review and optional PR delivery."""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlencode, urlsplit
import uuid

from maintenance_evidence import Collector, SLUG, digest, sanitize, select_work
from maintenance_sandbox import AgentFailure, ProcessFailure, run_agent, run_logged, sandbox_command
import tester
import maintenance_local


SKILL = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = Path.home() / ".config/yeying/tester/maintenance.json"
DEFAULT_LIMITS = {
    "history_limit": 10, "failure_projects_per_run": 1, "agent_seconds": 900, "cycle_seconds": 3600,
    "retry_seconds": 21600, "coverage_interval_seconds": 604800, "pr_recheck_seconds": 86400,
    "verification_wait_seconds": 600,
    "max_patch_files": 25, "max_patch_bytes": 256000,
}
PROTECTED_PATH = re.compile(r"(?:^|/)(?:\.git(?:hub)?|\.codex|\.claude|\.env(?:\..*)?|node_modules|vendor|credentials)(?:/|$)")
PROTECTED_FILE = re.compile(r"(?:^|/)(?:config\.(?:yaml|yml|toml|js)|auth\.json|.*\.(?:pem|key)|maintenance\.json|tester\.env)$")
WEAKENING = re.compile(r"\b(?:test|it|describe)\.(?:skip|fixme|fail|only)\s*\(|\b(?:route|request)\.fulfill\s*\(|\bwaitForTimeout\s*\(")
CYCLE_DEADLINE = ContextVar("tester_maintenance_deadline", default=None)
GIT_DIAGNOSTICS = ContextVar("tester_maintenance_git_diagnostics", default=None)


class Busy(RuntimeError):
    pass


def private_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary = tempfile.mkstemp(prefix=".maintenance-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_private(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        raise ValueError("Configuration and credential files must be regular files with permissions 0600 or stricter.")
    if path.stat().st_size > 1024 * 1024:
        raise ValueError("Configuration exceeds its size limit.")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("Configuration must contain a JSON object.")
    return value


def load_config(path):
    path = path.expanduser().absolute()
    config = read_private(path)
    allowed = {"schema_version", "mode", "tester_config", "state_dir", "published_report_root", "source_repositories",
               "fork_owner", "projects", "limits", "agent", "delivery", "notifications", "test_lock_file", "local_source", "private_report_root"}
    if set(config) - allowed or config.get("schema_version") != 1:
        raise ValueError("Unknown configuration keys or unsupported schema_version.")
    if config.get("mode", "analyze") not in ("analyze", "repair"):
        raise ValueError("mode must be analyze or repair.")
    config.setdefault("mode", "analyze")
    for key in ("tester_config", "state_dir"):
        if not isinstance(config.get(key), str) or not config[key]:
            raise ValueError(f"Set {key} in the maintenance configuration.")
        candidate = Path(config[key]).expanduser()
        config[key] = str((path.parent / candidate).absolute())
    read_private(Path(config["tester_config"]))
    tester.base_url(tester.connection_settings(config["tester_config"])[0])
    configured_limits = config.get("limits", {})
    if not isinstance(configured_limits, dict) or set(configured_limits) - set(DEFAULT_LIMITS):
        raise ValueError("Unknown maintenance limits.")
    limits = {**DEFAULT_LIMITS, **configured_limits}
    if any(type(value) is not int or value <= 0 for value in limits.values()):
        raise ValueError("Maintenance limits must be positive integers.")
    if not 1 <= limits["history_limit"] <= 50 or not 1 <= limits["failure_projects_per_run"] <= 5:
        raise ValueError("Use history_limit 1-50 and failure_projects_per_run 1-5.")
    if limits["cycle_seconds"] > 14400 or limits["agent_seconds"] > limits["cycle_seconds"]:
        raise ValueError("A cycle is bounded to four hours and must cover its agent time budget.")
    if limits["verification_wait_seconds"] > 3600:
        raise ValueError("Verification lock wait is limited to one hour.")
    config["limits"] = limits
    notifications = config.setdefault("notifications", {})
    if not isinstance(notifications, dict) or set(notifications) - {"enabled", "feishu_config", "deployer_common", "scene", "prefix"}:
        raise ValueError("Notifications contain unsupported fields.")
    if type(notifications.get("enabled", False)) is not bool:
        raise ValueError("notifications.enabled must be a boolean.")
    notifications.setdefault("enabled", False)
    if notifications["enabled"]:
        for key in ("feishu_config", "deployer_common"):
            target = notifications.get(key)
            if not isinstance(target, str) or not target:
                raise ValueError(f"Enabled Feishu notifications require notifications.{key}.")
            target_path = (path.parent / Path(target).expanduser()).absolute()
            if target_path.is_symlink() or not target_path.is_file():
                raise ValueError(f"Configured Feishu notification file is missing or unsafe: {key}.")
            if key == "feishu_config":
                if target_path.stat().st_mode & 0o077:
                    raise ValueError("Feishu configuration must have permissions 0600 or stricter.")
                if target_path.stat().st_size > 65536:
                    raise ValueError("Feishu configuration exceeds its size limit.")
            notifications[key] = str(target_path)
        if not isinstance(notifications.get("scene", "default_notify"), str) or not re.fullmatch(
                r"[a-z][a-z0-9_]{0,63}", notifications.get("scene", "default_notify")):
            raise ValueError("notifications.scene must be a lowercase Deployer notify scene.")
        notifications.setdefault("scene", "default_notify")
        if not isinstance(notifications.get("prefix", "[Tester维护]"), str):
            raise ValueError("notifications.prefix must be a string.")
        notifications.setdefault("prefix", "[Tester维护]")
    maintenance_local.local_settings(config, path)
    repositories = config.get("source_repositories", {})
    projects = config.get("projects", {})
    if not isinstance(repositories, dict) or not repositories or "tester" not in repositories:
        raise ValueError("Configure source_repositories including tester.")
    if not isinstance(projects, dict) or not projects:
        raise ValueError("Configure at least one project.")
    for name, location in repositories.items():
        if not SLUG.fullmatch(name) or not isinstance(location, str):
            raise ValueError("Source repositories use project slugs and checkout paths.")
        repositories[name] = str((path.parent / Path(location).expanduser()).resolve())
    for name, project in projects.items():
        if not SLUG.fullmatch(name) or not isinstance(project, dict) or set(project) - {"repositories", "writable_repositories", "checks"}:
            raise ValueError("Projects contain repositories, writable_repositories and checks.")
        targets = project.get("repositories", ["tester", name])
        if not isinstance(targets, list) or not targets or any(not isinstance(item, str) for item in targets) or set(targets) - set(repositories):
            raise ValueError(f"Unknown source repository for {name}.")
        project["repositories"] = sorted(set(targets))
        writable = project.get("writable_repositories", [item for item in ("tester", name) if item in targets])
        if not isinstance(writable, list) or not writable or any(not isinstance(item, str) for item in writable) or set(writable) - set(targets):
            raise ValueError("Writable repositories must be an explicit subset of the source repositories.")
        project["writable_repositories"] = sorted(set(writable))
        checks = project.get("checks", [])
        if not isinstance(checks, list):
            raise ValueError("Project checks must be an array.")
        for check in checks:
            if not isinstance(check, dict) or set(check) - {"repository", "project", "argv", "kind", "timeout_seconds", "result_file", "runner"}:
                raise ValueError("Unknown verification check fields.")
            if "runner" in check:
                if (check["runner"] != "local-source" or not config.get("local_source")
                        or check.get("kind") != "e2e" or "tester" not in targets or name not in targets
                        or set(check) - {"runner", "kind", "timeout_seconds"}):
                    raise ValueError("Local-source E2E uses fixed project, executable and result paths.")
                check.update(repository="tester", project=name, result_file=f"output/{name}.json",
                             argv=["python3", "/skill/scripts/maintenance_candidate.py", name])
            argv = check.get("argv")
            if check.get("repository") not in targets or not isinstance(argv, list) or not argv or any(not isinstance(a, str) for a in argv):
                raise ValueError("Checks require a configured repository and an argv array.")
            if check.get("kind") not in ("unit", "e2e"):
                raise ValueError("Checks must declare unit or e2e evidence.")
            if type(check.get("timeout_seconds", 600)) is not int or not 1 <= check.get("timeout_seconds", 600) <= limits["cycle_seconds"]:
                raise ValueError("Check timeout must fit within the cycle budget.")
            if check["kind"] == "e2e":
                if check.get("project", name) not in projects:
                    raise ValueError("E2E checks must identify a configured project.")
                result = check.get("result_file", "")
                if not result or Path(result).is_absolute() or ".." in Path(result).parts or Path(result).parts[0] != "output":
                    raise ValueError("E2E checks require a Playwright result_file under workspace output/.")
    agent = config.setdefault("agent", {})
    if not isinstance(agent, dict) or set(agent) - {"command", "command_root", "auth_file", "model", "provider_url", "reasoning_effort"}:
        raise ValueError("Unknown agent configuration keys.")
    if any(not isinstance(value, str) or not value for value in agent.values()):
        raise ValueError("Agent configuration values must be nonempty strings.")
    for key in ("command", "command_root", "auth_file"):
        if agent.get(key):
            agent[key] = str((path.parent / Path(agent[key]).expanduser()).absolute())
    if not agent.get("provider_url") and agent.get("auth_file"):
        auth_path = Path(agent["auth_file"])
        if auth_path.is_file():
            credentials = read_private(auth_path)
            if isinstance(credentials.get("url"), str) and credentials["url"].strip():
                agent["provider_url"] = credentials["url"].strip()
    if agent.get("reasoning_effort") and agent["reasoning_effort"] not in ("minimal", "low", "medium", "high", "xhigh"):
        raise ValueError("Use a supported Codex reasoning effort.")
    if agent.get("provider_url"):
        endpoint = urlsplit(agent["provider_url"])
        if endpoint.scheme != "https" or not endpoint.hostname or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:
            raise ValueError("The model provider requires an HTTPS URL without embedded credentials.")
    delivery = config.setdefault("delivery", {})
    if not isinstance(delivery, dict) or set(delivery) - {"enabled", "github_skill", "github_config", "author_name", "author_email"}:
        raise ValueError("Unknown GitHub delivery configuration keys.")
    if type(delivery.get("enabled", False)) is not bool:
        raise ValueError("delivery.enabled must be a boolean.")
    if config["mode"] == "repair" and not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", config.get("fork_owner", "")):
        raise ValueError("Repair mode requires the authorized personal fork_owner.")
    for key in ("test_lock_file", "published_report_root", "private_report_root"):
        if config.get(key):
            if not isinstance(config[key], str):
                raise ValueError("Configured filesystem locations must be strings.")
            config[key] = str((path.parent / Path(config[key]).expanduser()).absolute())
    for key in ("github_skill", "github_config"):
        if delivery.get(key):
            delivery[key] = str((path.parent / Path(delivery[key]).expanduser()).resolve())
    config["config_file"] = str(path)
    return config


@contextmanager
def lock_file(path, *, create=True, wait_seconds=0):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    flags = os.O_RDWR | (os.O_CREAT if create else 0) | os.O_NOFOLLOW
    descriptor = os.open(path, flags, 0o600)
    try:
        deadline = time.monotonic() + wait_seconds
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                delay = deadline - time.monotonic()
                if delay <= 0:
                    raise Busy("A test batch or another maintenance invocation holds the configured lock.") from None
                time.sleep(min(5, delay))
        yield
    finally:
        os.close(descriptor)


def git(repo, *arguments, timeout=90):
    deadline = CYCLE_DEADLINE.get()
    if deadline is not None:
        timeout = min(timeout, deadline - time.monotonic())
    if timeout <= 0:
        raise ProcessFailure("The maintenance cycle exhausted its time budget.")
    argv = ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-C", str(repo), *arguments]
    environment = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    environment.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes -o ConnectTimeout=15 -o StrictHostKeyChecking=yes")
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, start_new_session=True, env=environment) as process:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            stdout, stderr = process.communicate()
            git_diagnostic(argv, stdout, stderr, "timeout")
            raise ProcessFailure("A Git command exceeded its preparation time budget. See private git.log.") from None
        except BaseException:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            raise
    if process.returncode:
        git_diagnostic(argv, stdout, stderr, process.returncode)
        operation = arguments[0] if arguments else "command"
        raise ProcessFailure(f"Git {operation} failed with exit code {process.returncode}. See private git.log.", process.returncode)
    return stdout.strip()


def git_diagnostic(argv, stdout, stderr, result):
    """Keep bounded preparation diagnostics outside source and public receipts."""
    path = GIT_DIAGNOSTICS.get()
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "wb") as output:
        os.fchmod(output.fileno(), 0o600)
        remaining = max(0, 1024 * 1024 - os.fstat(output.fileno()).st_size)
        entry = json.dumps({"argv": argv, "result": result, "stdout": stdout[-32768:], "stderr": stderr[-32768:]},
                           ensure_ascii=False).encode() + b"\n"
        output.write(entry[:remaining])


def github_identity(remote):
    patterns = (r"git@github\.com:([^/]+)/([^/]+?)(?:\.git)?", r"https://github\.com/([^/]+)/([^/]+?)(?:\.git)?",
                r"ssh://git@github\.com/([^/]+)/([^/]+?)(?:\.git)?")
    for pattern in patterns:
        match = re.fullmatch(pattern, remote)
        if match and re.fullmatch(r"[A-Za-z0-9_.-]+", match[1]) and re.fullmatch(r"[A-Za-z0-9_.-]+", match[2]):
            return match[1], match[2]
    raise ValueError("Maintenance repository remotes must identify a GitHub repository without credentials.")


def fetch_github_main(repo, remote, url):
    """Try at most two credential-free transports for the same repository."""
    owner, repository = github_identity(url)
    try:
        git(repo, "fetch", "--no-tags", remote, "main")
        return url
    except ProcessFailure as error:
        if error.returncode is None:
            raise
    alternate = (f"git@github.com:{owner}/{repository}.git" if url.startswith("https://")
                 else f"https://github.com/{owner}/{repository}.git")
    git(repo, "remote", "set-url", remote, alternate)
    git(repo, "fetch", "--no-tags", remote, "main")
    return alternate


def classify_pending_fork_commits(messages):
    commits = [item.strip() for item in messages.split("\x00") if item.strip()]
    return bool(commits), any("[tester-maintenance:" not in item for item in commits)


def pending_fork_repositories(commits, changes):
    return sorted(name for name in changes if commits.get(name, {}).get("fork_has_unrelated", False))


def prepare_repositories(config, task, workspace):
    project_config = config["projects"][task["project"]]
    targets = project_config["repositories"]
    writable = set(project_config.get("writable_repositories", []))
    locations = workspace / "repositories"
    locations.mkdir(parents=True, mode=0o700)
    commits = {}
    for name in targets:
        source = Path(config["source_repositories"][name])
        remotes = git(source, "remote").splitlines()
        upstream = git(source, "remote", "get-url", "upstream" if "upstream" in remotes else "origin")
        owner, repository = github_identity(upstream)
        destination = locations / name
        git(source, "clone", "--template=", "--no-local", "--no-hardlinks", "--no-checkout",
            str(source), str(destination), timeout=120)
        git(destination, "remote", "set-url", "origin", upstream)
        git(destination, "remote", "add", "upstream", upstream)
        fetched_url = fetch_github_main(destination, "upstream", upstream)
        baseline = git(destination, "rev-parse", "FETCH_HEAD")
        pending = ""
        fork_head = None
        fork_has_unrelated = False
        if config["mode"] == "repair" and name in writable:
            origin = (f"https://github.com/{config['fork_owner']}/{repository}.git" if fetched_url.startswith("https://")
                      else f"git@github.com:{config['fork_owner']}/{repository}.git")
            if github_identity(origin) == (owner, repository):
                raise ValueError("Repair requires a personal fork distinct from the community repository.")
            git(destination, "remote", "set-url", "origin", origin)
            fetch_github_main(destination, "origin", origin)
            fork = git(destination, "rev-parse", "FETCH_HEAD")
            pending = git(destination, "log", "--format=%B%x00", f"{baseline}..{fork}")
            has_pending, fork_has_unrelated = classify_pending_fork_commits(pending)
            if has_pending and not fork_has_unrelated:
                git(destination, "checkout", "-B", "main", fork)
                ancestor = subprocess.run(["git", "-C", str(destination), "merge-base", "--is-ancestor", baseline, fork],
                                          capture_output=True, timeout=10).returncode == 0
                if not ancestor:
                    delivery = config.get("delivery", {})
                    git(destination, "-c", "user.name=" + delivery.get("author_name", "YeYing Tester maintenance"),
                        "-c", "user.email=" + delivery.get("author_email", "tester-maintenance@users.noreply.github.com"),
                        "-c", "commit.gpgsign=false", "merge", "--no-edit", "-m",
                        "merge: include current community main\n\n[tester-maintenance:" + task["fingerprint"] + "]", baseline)
                    baseline = git(destination, "rev-parse", "HEAD")
                else:
                    baseline = fork
            elif git(destination, "rev-parse", baseline + "^{tree}") == git(destination, "rev-parse", fork + "^{tree}"):
                baseline = fork  # Avoid copying a merge commit solely to synchronize history.
            fork_head = fork
        git(destination, "checkout", "-B", "main", baseline)
        commits[name] = {"head": baseline, "tree": git(destination, "rev-parse", "HEAD^{tree}"),
                         "community_head": git(destination, "rev-parse", "upstream/main"),
                         "pending_maintenance": bool(pending) and not fork_has_unrelated,
                         "fork_head": fork_head, "fork_has_unrelated": fork_has_unrelated,
                         "upstream": f"{owner}/{repository}",
                         "fetch_transport": "https" if fetched_url.startswith("https://") else "ssh"}
    return commits


def validate_result(value):
    required = {"status", "classification", "summary", "root_cause", "evidence", "coverage_findings", "proposed_changes", "limitations"}
    if not isinstance(value, dict) or set(value) != required:
        raise ValueError("Agent result does not match the maintenance contract.")
    if value["status"] not in {"analyzed", "changed", "no_change", "blocked"} or value["classification"] not in {"product", "test", "environment", "coverage", "unresolved"}:
        raise ValueError("Agent result has an unknown status or failure classification.")
    for field in ("summary", "root_cause"):
        if not isinstance(value[field], str) or len(value[field]) > 16000:
            raise ValueError("Agent result contains invalid summary text.")
    for field in ("evidence", "coverage_findings", "proposed_changes", "limitations"):
        if not isinstance(value[field], list) or len(value[field]) > 100 or any(not isinstance(item, str) or len(item) > 16000 for item in value[field]):
            raise ValueError("Agent result contains an invalid evidence list.")
    if value["status"] == "changed" and (not value["evidence"] or not value["root_cause"].strip()):
        raise ValueError("A source change requires a supported cause and attributable evidence.")
    return value


def inspect_changes(config, workspace, commits, secrets=()):
    changes, total_bytes = {}, 0
    for name, baseline in commits.items():
        repo = workspace / "repositories" / name
        if git(repo, "rev-parse", "HEAD") != baseline["head"]:
            raise ValueError("The agent changed Git history.")
        tracked = git(repo, "diff", "--name-only", "HEAD", "-z").split("\x00")
        untracked = git(repo, "ls-files", "--others", "--exclude-standard", "-z").split("\x00")
        files = sorted(set(filter(None, [*tracked, *untracked])))
        if not files:
            continue
        for file in files:
            path = Path(file)
            if (path.is_absolute() or ".." in path.parts or PROTECTED_PATH.search(file) or PROTECTED_FILE.search(file)
                    or path.name in (".gitattributes", ".gitmodules", ".gitignore")):
                raise ValueError("The proposed patch contains a protected configuration or control path.")
            location = repo / path
            if any(parent.is_symlink() for parent in [location, *location.parents] if parent != repo and repo in parent.parents):
                raise ValueError("The proposed patch traverses a symlink.")
            if location.is_symlink() or location.exists() and not location.is_file():
                raise ValueError("The proposed patch contains a symlink or non-regular file.")
            if location.exists():
                if location.stat().st_size > 2 * 1024 * 1024:
                    raise ValueError("A changed source file exceeds the 2 MiB inspection limit.")
                data = location.read_bytes()
                total_bytes += len(data)
                if b"\x00" in data or any(secret.encode() in data for secret in secrets if len(secret) >= 8):
                    raise ValueError("The proposed patch contains binary data or a configured secret.")
                text = data.decode("utf-8")
        patch = git(repo, "diff", "--no-ext-diff", "--no-textconv", "--unified=0", "HEAD", "--", *files)
        additions = "\n".join(line[1:] for line in patch.splitlines() if line.startswith("+") and not line.startswith("+++"))
        additions += "\n" + "\n".join((repo / file).read_text() for file in untracked if file and (repo / file).is_file())
        from maintenance_evidence import SENSITIVE
        if any(pattern.search(additions) for pattern in SENSITIVE[:7]):
            raise ValueError("The proposed patch adds credential-shaped content.")
        if WEAKENING.search(additions):
            raise ValueError("The proposed patch adds a skip, exclusive test, expected failure, mock fulfillment or fixed sleep.")
        if any(re.search(r"(?:^|/)(?:tests?|__tests__)/|(?:[._](?:spec|test)\.[^/]+)$", file)
               for file in git(repo, "diff", "--diff-filter=D", "--name-only", "HEAD").splitlines()):
            raise ValueError("Automatic delivery does not delete existing test files.")
        git(repo, "diff", "--check")
        changes[name] = files
    if sum(map(len, changes.values())) > config["limits"]["max_patch_files"] or total_bytes > config["limits"]["max_patch_bytes"]:
        raise ValueError("The proposed patch exceeds its configured review budget.")
    return changes


def source_snapshot(workspace, changes):
    return {name: {file: digest((workspace / "repositories" / name / file).read_text())
                   if (workspace / "repositories" / name / file).is_file() else "deleted" for file in files}
            for name, files in changes.items()}


def check_e2e_result(path, project, started, baseline=None, output_root=None, trusted_node_file=None):
    if output_root is not None:
        output_root = Path(output_root)
        if output_root.is_symlink() or not path.resolve().is_relative_to(output_root.resolve()):
            raise ValueError("The E2E artifact must remain inside the invocation output directory.")
        current = path
        while current != output_root:
            if current.is_symlink():
                raise ValueError("The E2E artifact path contains a symlink.")
            if current.parent == current:
                raise ValueError("The E2E artifact escaped its output directory.")
            current = current.parent
    if path.parent.is_symlink() or path.is_symlink() or not path.is_file() or path.stat().st_size > 16 * 1024 * 1024 or path.stat().st_mtime < started:
        raise ValueError("The E2E verification did not produce a fresh bounded result file.")
    result = json.loads(path.read_text())
    if not isinstance(result, dict) or not isinstance(result.get("cases"), list) or any(not isinstance(case, dict) for case in result["cases"]):
        raise ValueError("The E2E result has an invalid execution structure.")
    cases = [case for case in result["cases"] if case.get("project") == project]
    if result.get("status") != "passed" or not cases or any(case.get("outcome") != "expected" or case.get("expected_status") != "passed" for case in cases):
        raise ValueError("E2E verification needs executed passing assertions with no skipped, flaky or expected-failure cases.")
    if trusted_node_file is not None:
        if project != "node":
            raise ValueError("Unexpected trusted Node result for another project.")
        check_e2e_result(trusted_node_file, "node", started)
        host = json.loads(trusted_node_file.read_text())
        cases.extend(host["cases"])
        result["trusted_node_result_sha256"] = digest(host)
    identifiers = set()
    for case in cases:
        identifier, file, case_ids, attempts = (case.get(field) for field in ("id", "file", "case_ids", "attempts"))
        if (not isinstance(identifier, str) or not identifier or identifier in identifiers
                or not isinstance(file, str) or not re.fullmatch(r"products/" + project + r"/tests/[\w./-]+\.spec\.ts", file)
                or ".." in Path(file).parts or not isinstance(case_ids, list)
                or any(not isinstance(value, str) or not re.fullmatch(r"[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-\d{3}", value) for value in case_ids)
                or not isinstance(attempts, list) or len(attempts) != 1 or not isinstance(attempts[0], dict)
                or attempts[0].get("status") != "passed" or attempts[0].get("retry") != 0):
            raise ValueError("E2E verification requires unique cases with source locations and one actual passing attempt.")
        identifiers.add(identifier)
    previous = (baseline or {}).get("cases", [])
    expected_ids = {case_id for case in previous for case_id in case.get("case_ids", [])}
    actual_ids = {case_id for case in cases for case_id in case.get("case_ids", [])}
    if len(cases) < len(previous) or not expected_ids.issubset(actual_ids):
        raise ValueError("E2E verification dropped previously observed scenarios or case IDs.")
    def scenario_counts(values):
        return Counter((case.get("file"), tuple(sorted(case.get("case_ids", [])))) for case in values)
    if scenario_counts(previous) - scenario_counts(cases):
        raise ValueError("E2E verification dropped a previously observed source scenario.")
    return {"kind": "e2e", "project": project, "passed": len(cases), "result_sha256": digest(result)}


def affected_projects(config, task, changes):
    required = {task["project"]}
    for repository, files in changes.items():
        if repository in config["projects"]:
            required.add(repository)
        if repository == "tester":
            for file in files:
                match = re.match(r"products/([^/]+)/", file)
                if match and match[1] in config["projects"]:
                    required.add(match[1])
                elif file.startswith(("shared/", "scripts/")) or file.startswith("playwright") or file in ("package.json", "package-lock.json"):
                    required.update(config["projects"])
    return required


def verify(config, task, workspace, private, commits, remaining, changes=None):
    required = affected_projects(config, task, changes or {})
    checks = []
    for project in sorted(required):
        for check in config["projects"].get(project, {}).get("checks", []):
            candidate = dict(check)
            candidate.setdefault("project", project)
            if candidate not in checks:
                checks.append(candidate)
    covered = {check.get("project", task["project"]) for check in checks if check["kind"] == "e2e"}
    if required - covered:
        raise ValueError("Automatic PR delivery requires real E2E verification for affected projects " + ", ".join(sorted(required - covered)) + ".")
    home = private / "verification-home"
    home.mkdir(mode=0o700)
    receipts = []
    for index, check in enumerate(checks):
        started = time.time()
        result_file = workspace / check["result_file"] if check.get("result_file") else None
        if result_file and (result_file.exists() or result_file.is_symlink()):
            raise ValueError("The E2E result_file already exists before verification.")
        log = private / f"verification-{index}.log"
        timeout = min(check.get("timeout_seconds", 600), remaining())
        if check.get("runner") == "local-source":
            receipt = maintenance_local.run_local(config, check["project"], workspace, home,
                                                  private, commits, changes or {}, log, timeout)
        else:
            argv = sandbox_command(config["agent"], workspace, home, commits, check["argv"], writable=True,
                                   cwd="/workspace/repositories/" + check["repository"])
            receipt = run_logged(argv, workspace, log, timeout)
        receipt.update({"repository": check["repository"], "argv": check["argv"], "kind": check["kind"]})
        if check["kind"] == "e2e":
            project = check.get("project", task["project"])
            baseline = task["evidence"].get("last_executed") if project == task["project"] else None
            trusted = private / "node-trusted/node.json" if receipt.get("trusted_node_cases") else None
            receipt.update(check_e2e_result(result_file, project, started, baseline, workspace / "output", trusted))
        receipts.append(receipt)
    return receipts


def prepare_verification(workspace, changes, commits):
    """Keep the reviewed patch and remove model-created ignored execution artifacts."""
    for name in commits:
        repo = workspace / "repositories" / name
        if name in changes:
            git(repo, "add", "--", *changes[name])
        git(repo, "clean", "-ffdx")
    output = workspace / "output"
    if output.is_symlink():
        output.unlink()
    elif output.exists():
        shutil.rmtree(output)
    output.mkdir(mode=0o700)


def configured_secrets(config):
    secrets = [tester.connection_settings(config["tester_config"])[1]]
    auth = config.get("agent", {}).get("auth_file")
    if auth and Path(auth).is_file():
        value = read_private(Path(auth))
        if isinstance(value.get("OPENAI_API_KEY"), str):
            secrets.append(value["OPENAI_API_KEY"])
        if isinstance(value.get("tokens"), dict):
            secrets.extend(item for item in value["tokens"].values() if isinstance(item, str))
    return secrets


def github_read(delivery, upstream, endpoint):
    """Read existing metadata through the installed GitHub skill's credential loader."""
    scripts = str(Path(delivery["github_skill"]) / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    from github_auth import credentials_for
    from github_config import load
    from urllib.request import Request, urlopen
    settings = load(Path(delivery["github_config"]), "api").resolve(upstream)
    credential = credentials_for(settings, require_fork=False)
    request = Request("https://api.github.com/repos/" + upstream + endpoint, headers={
        "Accept": "application/vnd.github+json", "Authorization": "Bearer " + credential.pull_request_token,
        "User-Agent": "yeying-tester-maintenance",
    })
    with urlopen(request, timeout=30) as response:
        raw = response.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError("Existing GitHub PR metadata exceeds its inspection budget.")
    return json.loads(raw)


def existing_delivery_pr(delivery, upstream, fork_owner):
    query = urlencode({"state": "open", "head": fork_owner + ":main", "base": "main", "per_page": 1})
    values = github_read(delivery, upstream, "/pulls?" + query)
    if not isinstance(values, list):
        raise ValueError("GitHub did not return a valid pull-request list.")
    return values[0] if values else None


def publication_text(task, result, receipts, existing=None, *, pending=False):
    title = ("test: maintain E2E regressions and user-journey coverage" if pending
             else f"test({task['project']}): address E2E findings and coverage")
    lines = ["## Tester maintenance evidence", "", result["summary"], "", "### Diagnosis", "",
             result["root_cause"], "", *["- " + item for item in result["evidence"]], "", "### Verification", "",
             *[f"- `{item['repository']}` `{json.dumps(item['argv'], ensure_ascii=False)}` completed with exit code 0" for item in receipts],
             "", "### Coverage review", "", *["- " + item for item in result["coverage_findings"]],
             "", "### Limits", "", *["- " + item for item in result["limitations"]],
             "", f"Maintenance fingerprint `{task['fingerprint']}`", "", "No merge or deployment was performed."]
    body = "\n".join(lines) + "\n"
    if existing:
        previous = existing.get("body") or ""
        if task["fingerprint"] not in previous:
            body = previous.rstrip() + "\n\n---\n\n" + body
        else:
            body = previous
        title = "test: maintain E2E regressions and user-journey coverage"
    if len(body) > 60000:
        raise ValueError("The cumulative PR description needs maintainer consolidation before another publication.")
    return title, body


def publish(config, task, workspace, private, commits, changes, receipts, result, remaining):
    delivery = config["delivery"]
    if not delivery.get("enabled"):
        return {"status": "verified", "reason": "GitHub delivery is disabled.", "repositories": {}}
    skill = Path(delivery.get("github_skill", ""))
    wrapper = skill / "scripts/github_delivery.py"
    if not wrapper.is_file() or not delivery.get("github_config"):
        raise ValueError("Configure the installed yeying-github skill and its private credential file.")
    read_private_toml = Path(delivery["github_config"])
    if not read_private_toml.is_file() or read_private_toml.stat().st_mode & 0o077:
        raise ValueError("GitHub credentials must be a private configuration file.")
    published = {}
    for name, files in changes.items():
        repo = workspace / "repositories" / name
        existing = existing_delivery_pr(delivery, commits[name]["upstream"], config["fork_owner"])
        title, description = publication_text(task, result, receipts, existing,
                                              pending=commits[name].get("pending_maintenance", False))
        message = title + f"\n\n[tester-maintenance:{task['fingerprint']}]"
        git(repo, "add", "--", *files)
        git(repo, "-c", "user.name=" + delivery.get("author_name", "YeYing Tester maintenance"),
            "-c", "user.email=" + delivery.get("author_email", "tester-maintenance@users.noreply.github.com"),
            "-c", "commit.gpgsign=false", "commit", "-m", message)
        verified_tree = git(repo, "rev-parse", "HEAD^{tree}")
        body = private / ("pr-" + name + ".md")
        body.write_text(description)
        body.chmod(0o600)
        argv = [sys.executable, str(wrapper), "--config", delivery["github_config"], "--mode", "api", "--title", title,
                "--body-file", str(body)]
        run_logged([*argv, "--dry-run"], repo, private / ("delivery-dry-run-" + name + ".log"), min(300, remaining()))
        run_logged(argv, repo, private / ("delivery-" + name + ".log"), min(600, remaining()))
        head = git(repo, "rev-parse", "HEAD")
        if head != git(repo, "rev-parse", "origin/main") or verified_tree != git(repo, "rev-parse", "HEAD^{tree}"):
            raise ValueError("GitHub delivery did not align the verified tree and origin/main.")
        text = (private / ("delivery-" + name + ".log")).read_text()
        urls = re.findall(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/\d+", text)
        expected_prefix = "https://github.com/" + commits[name]["upstream"] + "/pull/"
        if not urls or not urls[-1].startswith(expected_prefix):
            raise ValueError("GitHub delivery did not return a pull request URL for the configured community repository.")
        published[name] = {"commit": head, "pr": urls[-1], "files": files}
        private_json(private / "delivery-receipt.json", {"status": "publishing", "repositories": published})
    private_json(private / "delivery-receipt.json", {"status": "published", "repositories": published})
    return {"status": "published", "repositories": published}


def task_prompt(task, phase, commits, writable_repositories=None):
    return (SKILL / "references/maintenance-prompt.md").read_text() + "\n\n" + json.dumps({
        "trusted_assignment": {"phase": phase, "project": task["project"], "kind": task["kind"],
                               "review_coverage": task.get("review_coverage", False),
                               "source_repositories": list(commits),
                               "writable_repositories": list(writable_repositories or []) if phase == "repair" else [],
                               "source_commits": commits, "evidence_file": "/workspace/evidence.json"},
        "output": "Return only the maintenance-result JSON. Source repositories are under /workspace/repositories/.",
    }, ensure_ascii=False)


def process_task(config, task, run, remaining):
    private = run / (task["project"] + "-" + task["kind"])
    private.mkdir(mode=0o700)
    workspace = private / "workspace"
    workspace.mkdir(mode=0o700)
    diagnostics = GIT_DIAGNOSTICS.set(private / "git.log")
    try:
        commits = prepare_repositories(config, task, workspace)
    finally:
        GIT_DIAGNOSTICS.reset(diagnostics)
    private_json(workspace / "evidence.json", task)
    private_json(private / "source-commits.json", commits)
    secrets = configured_secrets(config)
    value, receipt = run_agent(config["agent"], workspace, private, commits, "analysis", task_prompt(task, "analysis", commits),
                               min(config["limits"]["agent_seconds"], remaining()))
    result = sanitize(validate_result(value), secrets)
    private_json(private / "analysis.json", {"result": result, "process": receipt})
    if inspect_changes(config, workspace, commits, secrets):
        raise ValueError("The analysis phase changed repository files.")
    outcome = {"status": result["status"] if result["status"] in ("blocked", "no_change") else "analyzed",
               "project": task["project"], "kind": task["kind"], "result": result}
    if result["classification"] == "unresolved":
        return {**outcome, "status": "blocked", "reason": "The analysis did not establish a cause."}
    if config["mode"] != "repair" or result["status"] in ("blocked", "no_change"):
        if config["mode"] == "repair" and task["kind"] == "failure" and result["status"] == "no_change":
            return {**outcome, "status": "blocked", "reason": "No verified recovery for this failed batch."}
        return outcome
    writable = config["projects"][task["project"]]["writable_repositories"]
    private_json(workspace / "analysis.json", result)
    value, receipt = run_agent(config["agent"], workspace, private, commits, "repair", task_prompt(task, "repair", commits, writable),
                               min(config["limits"]["agent_seconds"], remaining()),
                               writable_repositories=writable)
    result = sanitize(validate_result(value), secrets)
    changes = inspect_changes(config, workspace, commits, secrets)
    if set(changes) - set(config["projects"][task["project"]]["writable_repositories"]):
        raise ValueError("The proposed patch changes a read-only dependency repository.")
    private_json(private / "repair.json", {"result": result, "process": receipt, "changes": changes})
    if not changes:
        if task["kind"] == "failure" or result["status"] != "no_change" or result["classification"] == "unresolved":
            return {**outcome, "status": "blocked", "result": result, "reason": "Repair produced no supported patch."}
        return {**outcome, "status": "no_change", "result": result}
    if result["status"] != "changed" or result["classification"] == "unresolved":
        raise ValueError("Source changes disagree with the agent's supported repair result.")
    # Reject changes that no configured runner can execute before waiting on the GPU.
    for affected in affected_projects(config, task, changes):
        if any(check.get("runner") == "local-source" for check in config["projects"].get(affected, {}).get("checks", [])):
            maintenance_local.validate_scope(affected, changes)
    patch_before_verification = source_snapshot(workspace, changes)
    prepare_verification(workspace, changes, commits)
    wait = min(config["limits"]["verification_wait_seconds"], max(0, remaining() - 120))
    with lock_file(Path(config.get("test_lock_file", config["state_dir"] + "/verification.lock")), wait_seconds=wait):
        receipts = verify(config, task, workspace, private, commits, remaining, changes)
    # Verification runs untrusted repository code. Check its effects before committing anything.
    final_changes = inspect_changes(config, workspace, commits, secrets)
    if final_changes != changes or source_snapshot(workspace, final_changes) != patch_before_verification:
        raise ValueError("Verification changed the proposed source patch.")
    private_json(private / "verification.json", receipts)
    if config["delivery"].get("enabled"):
        blocked_repositories = pending_fork_repositories(commits, changes)
        if blocked_repositories:
            raise ValueError("Automatic PR delivery is blocked for changed repositories with unrelated work on the personal fork: "
                             + ", ".join(blocked_repositories) + ". Other project maintenance can continue.")
    delivery = publish(config, task, workspace, private, commits, changes, receipts, result, remaining)
    return {**outcome, **delivery, "result": result, "verification": receipts}


def doctor(config):
    checks = {"tester_credentials": True, "bubblewrap": bool(shutil.which("bwrap")), "repositories": {}, "agent": {}}
    for name, path in config["source_repositories"].items():
        checks["repositories"][name] = Path(path).is_dir() and (Path(path) / ".git").exists()
    agent = config.get("agent", {})
    checks["agent"] = {"command": bool(agent.get("command") and os.access(agent["command"], os.X_OK)),
                       "auth_file": bool(agent.get("auth_file") and Path(agent["auth_file"]).is_file()),
                       "command_root": bool(agent.get("command_root") and Path(agent["command_root"]).is_dir())}
    if config.get("local_source"):
        checks["local_source_prerequisites"] = maintenance_local.readiness(config["local_source"])
    checks["mode"] = config["mode"]
    checks["delivery_enabled"] = config["delivery"].get("enabled", False)
    notifications = config.get("notifications", {})
    checks["notifications"] = {
        "enabled": notifications.get("enabled", False),
        "feishu_config": bool(notifications.get("feishu_config") and Path(notifications["feishu_config"]).is_file()),
        "deployer_common": bool(notifications.get("deployer_common") and Path(notifications["deployer_common"]).is_file()),
    }
    checks["ready_for_scheduled_reporting"] = (
        checks["notifications"]["enabled"] and checks["notifications"]["feishu_config"]
        and checks["notifications"]["deployer_common"]
    )
    checks["projects_without_e2e_verification"] = [name for name, value in config["projects"].items()
                                                if not any(check["kind"] == "e2e" for check in value.get("checks", []))]
    checks["ready_for_analysis"] = checks["bubblewrap"] and all(checks["repositories"].values()) and all(checks["agent"].values())
    checks["scheduler_installed_by_this_command"] = False
    return checks


def track_delivery(state, outcome):
    repositories = outcome.get("repositories") or outcome.get("delivery", {}).get("repositories", {})
    for details in repositories.values():
        url, head = details.get("pr", ""), details.get("commit", "")
        if (re.fullmatch(r"https://github[.]com/[\w.-]+/[\w.-]+/pull/[1-9]\d*", url)
                and re.fullmatch("[a-f0-9]{40}", head)):
            state.setdefault("pull_requests", {})[url] = {"head": head, "status": "open"}


def refresh_pull_requests(config, state, remaining):
    """Report merges only after GitHub confirms the tracked commit and fork."""
    if not config.get("delivery", {}).get("enabled"):
        return []
    updates = []
    pending = state.get("pull_requests", {})
    for url in sorted(pending, key=lambda item: pending[item].get("checked_at", 0)):
        item = pending[url]
        if item.get("status") in ("closed", "merged"):
            continue
        match = re.fullmatch(r"https://github[.]com/([\w.-]+/[\w.-]+)/pull/([1-9]\d*)", url)
        if not match:
            continue
        if len(updates) == 5 or remaining() < 35:
            break
        upstream, number = match.groups()
        status = "unknown"
        try:
            data = github_read(config["delivery"], upstream, "/pulls/" + number)
            if (data["base"]["repo"]["full_name"] == upstream and data["base"]["ref"] == "main"
                    and data["head"]["repo"]["full_name"] == config["fork_owner"] + "/" + upstream.split("/")[1]
                    and data["head"]["ref"] == "main" and data["number"] == int(number)):
                if data["head"]["sha"] != item["head"]:
                    status = "head_changed"
                elif data.get("merged_at"):
                    status = "merged"
                elif data.get("state") in ("open", "closed"):
                    status = data["state"]
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, ImportError):
            # One unavailable readback must not interrupt analysis of new failures.
            pass
        item.update(status=status, checked_at=time.time())
        updates.append({"pr": url, "status": status, "head": item["head"]})
    return updates


def load_state(root):
    path = root / "state.json"
    if not path.exists():
        return {"schema_version": 1, "work": {}, "coverage": {}}
    state = read_private(path)
    if state.get("schema_version") != 1 or not isinstance(state.get("work"), dict) or not isinstance(state.get("coverage"), dict):
        raise ValueError("Unsupported or damaged maintenance state. Preserve the file for investigation.")
    return state


def run_cycle(config, *, collect_only=False, projects=None):
    root = Path(config["state_dir"])
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if root.is_symlink() or root.stat().st_mode & 0o077:
        raise ValueError("The maintenance state directory must be private, with permissions 0700.")
    started = time.monotonic()
    deadline = started + config["limits"]["cycle_seconds"]

    def remaining():
        budget = int(deadline - time.monotonic())
        if budget <= 0:
            raise ProcessFailure("The maintenance cycle exhausted its time budget.")
        return budget

    with lock_file(root / "maintenance.lock"):
        state = load_state(root)
        run_id = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ-") + uuid.uuid4().hex[:8]
        run = root / "runs" / run_id
        run.mkdir(parents=True, mode=0o700)
        summary = {"run": run_id, "mode": "collect" if collect_only else config["mode"], "status": "running", "items": []}
        try:
            CYCLE_DEADLINE.set(deadline)
            packet = Collector(config, remaining=remaining).collect(projects)
            private_json(run / "evidence.json", packet)
            tasks = select_work(packet, state, config)
            private_json(run / "work-items.json", tasks)
            summary["selected"] = [{key: item.get(key) for key in ("project", "kind", "fingerprint", "review_coverage")} for item in tasks]
            summary["projects"] = {}
            for name, data in packet.get("projects", {}).items():
                latest = data.get("latest") or {}
                executed = data.get("last_executed") or {}
                summary["projects"][name] = {"run": latest.get("run"), "stage": latest.get("stage"),
                                             "executed_run": executed.get("run"), "counts": executed.get("counts")}
            queue = packet["overview"].get("queue", {})
            if collect_only:
                summary["status"] = "collected"
            elif queue.get("active") or queue.get("queued", 0):
                summary["status"] = "deferred"
                summary["reason"] = "Tester has an active or queued batch. No model or source change was started."
            else:
                summary["pull_requests"] = refresh_pull_requests(config, state, remaining)
                if summary["pull_requests"]:
                    private_json(root / "state.json", state)
                for task in tasks:
                    task["tracked_pull_requests"] = summary["pull_requests"]
                    remaining()
                    try:
                        outcome = process_task(config, task, run, remaining)
                    except (Busy, OSError, ValueError, ProcessFailure, subprocess.SubprocessError) as error:
                        outcome = {"project": task["project"], "kind": task["kind"], "status": "blocked",
                                   "reason": sanitize(str(error), configured_secrets(config))}
                        if isinstance(error, AgentFailure):
                            outcome["error_code"] = error.code
                        directory = run / (task["project"] + "-" + task["kind"])
                        for filename in ("repair.json", "analysis.json"):
                            evidence = directory / filename
                            if evidence.is_file():
                                outcome["result"] = read_private(evidence)["result"]
                                break
                        verification = directory / "verification.json"
                        if verification.is_file():
                            outcome["verification"] = read_private(verification)
                        partial = directory / "delivery-receipt.json"
                        if partial.is_file():
                            outcome["delivery"] = read_private(partial)
                    latest = task.get("evidence", {}).get("latest") or {}
                    outcome["batch"] = latest.get("run")
                    outcome["stage"] = latest.get("stage")
                    outcome["service"] = task.get("evidence", {}).get("preflight_service")
                    summary["items"].append(outcome)
                    track_delivery(state, outcome)
                    state["work"][task["fingerprint"]] = {"checked_at": time.time(), "status": outcome["status"],
                                                            "run": run_id, "project": task["project"]}
                    if task.get("review_coverage") and outcome["status"] not in ("blocked", "deferred"):
                        state["coverage"][task["project"]] = {"checked_at": time.time(), "run": run_id}
                    private_json(root / "state.json", state)
                    private_json(run / "summary.json", summary)
                    if outcome.get("error_code", "").startswith("model-"):
                        summary["remaining_work_deferred"] = "A model account or provider blocker applies to the remaining tasks."
                        break
                summary["status"] = "completed" if all(item["status"] != "blocked" for item in summary["items"]) else "needs-attention"
        except BaseException as error:
            summary["status"] = "interrupted" if isinstance(error, (KeyboardInterrupt, InterruptedError)) else "failed"
            summary["reason"] = sanitize(str(error), configured_secrets(config))
            raise
        finally:
            CYCLE_DEADLINE.set(None)
            summary["duration_seconds"] = round(time.monotonic() - started, 3)
            private_json(run / "summary.json", summary)
            private_json(root / "latest.json", summary)
        return summary


def apply_tester_patch(config, project, workspace, commits, path):
    if (path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077
            or path.stat().st_size > config["limits"]["max_patch_bytes"]):
        raise ValueError("Supply a private, bounded regular Tester patch file.")
    if "tester" not in config["projects"][project]["writable_repositories"]:
        raise ValueError("Tester is read-only for this project.")
    repo = workspace / "repositories/tester"
    git(repo, "apply", "--index", "--whitespace=error", "--", str(path.absolute()))
    changes = inspect_changes(config, workspace, commits, configured_secrets(config))
    if set(changes) != {"tester"} or any(
            not (file.startswith("products/" + project + "/") or file == "docs/test-cases/" + project + ".md")
            for file in changes["tester"]):
        raise ValueError("The patch must contain only the selected product's Tester files and case guide.")
    return changes


def verify_project(config, project, patch=None):
    """Exercise the configured gate on a fresh upstream clone, with no edit or delivery."""
    if project not in config["projects"] or not config.get("test_lock_file"):
        raise ValueError("Verification requires a configured project and the batch lock.")
    root = Path(config["state_dir"])
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if root.is_symlink() or root.stat().st_mode & 0o077:
        raise ValueError("Verification requires a private state directory.")
    deadline = time.monotonic() + config["limits"]["cycle_seconds"]

    def remaining():
        seconds = int(deadline - time.monotonic())
        if seconds <= 0:
            raise ProcessFailure("Verification exhausted its time budget.")
        return seconds

    with lock_file(root / "maintenance.lock"):
        private = Path(tempfile.mkdtemp(prefix="verify-" + project + "-", dir=root))
        workspace = private / "workspace"
        workspace.mkdir(mode=0o700)
        token = CYCLE_DEADLINE.set(deadline)
        diagnostics = GIT_DIAGNOSTICS.set(private / "git.log")
        try:
            packet = Collector(config, remaining=remaining).collect([project])
            if packet["overview"]["queue"].get("active") or packet["overview"]["queue"].get("queued"):
                raise Busy("Tester has an active or queued batch.")
            task = {"project": project, "evidence": packet["projects"][project]}
            commits = prepare_repositories({**config, "mode": "analyze"}, task, workspace)
            private_json(private / "source-commits.json", commits)
            changes = apply_tester_patch(config, project, workspace, commits, patch) if patch else {}
            snapshot = source_snapshot(workspace, changes)
            prepare_verification(workspace, changes, commits)
            with lock_file(Path(config["test_lock_file"])):
                receipts = verify(config, task, workspace, private, commits, remaining, changes)
            if (inspect_changes(config, workspace, commits, configured_secrets(config)) != changes
                    or source_snapshot(workspace, changes) != snapshot):
                raise ValueError("Verification changed the proposed source patch.")
            if changes:
                private_json(private / "verified-files.json", snapshot)
            private_json(private / "verification.json", receipts)
            return {"status": "verified", "project": project, "verification": receipts}
        finally:
            GIT_DIAGNOSTICS.reset(diagnostics)
            CYCLE_DEADLINE.reset(token)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor")
    commands.add_parser("status")
    check = commands.add_parser("verify-project")
    check.add_argument("project")
    check.add_argument("--tester-patch", type=Path, help="Optional private product-scoped diff against Tester main")
    run = commands.add_parser("run")
    run.add_argument("--collect-only", action="store_true")
    run.add_argument("--project", action="append", help="Limit this invocation to a configured project")
    args = parser.parse_args()

    def stop(signum, frame):
        raise InterruptedError("Maintenance invocation received a stop signal.")

    signal.signal(signal.SIGTERM, stop)
    try:
        config = load_config(args.config)
        if args.command == "doctor":
            value = doctor(config)
        elif args.command == "verify-project":
            value = verify_project(config, args.project, args.tester_patch)
        elif args.command == "status":
            latest = Path(config["state_dir"]) / "latest.json"
            value = read_private(latest) if latest.exists() else {"status": "never-run"}
        else:
            if args.project and set(args.project) - set(config["projects"]):
                raise ValueError("Requested project is not configured for maintenance.")
            value = run_cycle(config, collect_only=args.collect_only, projects=args.project)
        print(json.dumps(value, ensure_ascii=False, indent=2))
        return 2 if value.get("status") in ("failed", "needs-attention", "interrupted") else 0
    except Busy as error:
        print(json.dumps({"status": "deferred", "reason": str(error)}))
        return 0
    except (OSError, ValueError, ProcessFailure, subprocess.SubprocessError) as error:
        # Do not print raw subprocess output, HTTP response bodies or credential configuration.
        print(json.dumps({"status": "failed", "reason": str(error)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
