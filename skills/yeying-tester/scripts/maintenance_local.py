"""Trusted local service setup. Candidate code runs exclusively inside bubblewrap."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shlex
import sys
import time
from urllib.parse import urlsplit

from maintenance_sandbox import ProcessFailure, run_logged, sandbox_command


STATIC = {"book", "marketplace"}


def local_settings(config, path):
    settings = config.get("local_source")
    if settings is None:
        return
    required = {"tester_home", "node_home", "source_root", "runtime", "env_file"}
    if not isinstance(settings, dict) or set(settings) - {"trusted_node_checks"} != required:
        raise ValueError("local_source requires tester_home, node_home, source_root, runtime and env_file.")
    if type(settings.get("trusted_node_checks", False)) is not bool:
        raise ValueError("trusted_node_checks must be a boolean.")
    for key in required:
        value = settings[key]
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Expected a local source path.")
        settings[key] = str((path.parent / Path(value).expanduser()).absolute())
    if not config.get("test_lock_file"):
        raise ValueError("Local verification must share the Tester batch lock.")


def readiness(settings):
    home = Path(settings["tester_home"])
    node = Path(settings["node_home"])
    return {
        "manager": (home / "scripts/local-source-services.py").is_file(),
        "browser_runtime": (home / "scripts/browser-runtime.sh").is_file(),
        "playwright": (home / "node_modules/@playwright/test/cli.js").is_file(),
        "browser": any((home / "browsers").glob("chromium-*/chrome-linux*/chrome")),
        "node": all(os.access(node / "bin" / name, os.X_OK) for name in ("node", "npm")),
        "sources": Path(settings["source_root"]).is_dir(),
        "private_env": Path(settings["env_file"]).is_file() and not Path(settings["env_file"]).stat().st_mode & 0o077,
    }


def validate_scope(project, changes):
    # A deployed manager fetches community main. Never credit it with executing
    # edits to the manager itself or to a service's unmerged source.
    for name, files in changes.items():
        if name == "tester":
            if any(not file.startswith(("products/", "docs/test-cases/")) for file in files):
                raise ValueError("Shared Tester changes need independent full-suite verification.")
            if any(not (file.startswith(f"products/{project}/") or file == f"docs/test-cases/{project}.md")
                   for file in files):
                raise ValueError("This local verification workspace covers only the selected product. Split cross-project edits.")
        elif name != project or project not in STATIC | {"wallet"}:
            raise ValueError("Service source changes need an isolated candidate service builder.")


def fixture_environment(path):
    # Only generated per-batch values. Do not source shell from a subprocess or
    # copy the deployment .env, controller credentials or shared provider keys.
    result = {}
    for entry in path.read_text().splitlines():
        words = shlex.split(entry)
        if len(words) != 2 or words[0] != "export" or "=" not in words[1]:
            raise ValueError("Malformed local service export.")
        key, value = words[1].split("=", 1)
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
            raise ValueError("Invalid local service variable.")
        if key.startswith(("TESTER_", "WALLET_REPO_PATH", "WALLET_EXTENSION_PATH")):
            continue
        if key.endswith(("_URL", "_PORT")):
            address = urlsplit(value)
            if address.scheme != "http" or address.hostname not in {"127.0.0.1", "localhost", "::1"} or address.username:
                continue
            result[key] = value
        elif key in {
            "NODE_TEST_ADMIN_PRIVATE_KEY", "NODE_TEST_DATABASE", "ROUTER_LOCAL_TOPUP_CALLBACK_TOKEN",
            "ROUTER_RESPONSES_E2E_DATABASE_DISPOSABLE", "ROUTER_RESPONSES_E2E_DB_NAME",
            "ROUTER_RESPONSES_E2E_ENABLED", "WAREHOUSE_USER", "WAREHOUSE_PASS",
            "WAREHOUSE_AUTH_TOKEN", "CHAT_ACCESS_CODE", "SOCIAL_SIWE_DOMAIN",
            "PROJECT_TEST_MEMBER_EMAIL", "PROJECT_TEST_MEMBER_PASSWORD",
        }:
            result[key] = value
    return result


@contextmanager
def services(settings, project, commits, private, budget):
    if project in STATIC:
        yield {}, {}
        return
    directory = private / ("fixture-" + project)
    directory.mkdir(mode=0o700)
    home = Path(settings["tester_home"]).resolve()
    manager = home / "scripts/local-source-services.py"
    state = directory / "state.json"
    exports = directory / "env.sh"
    manifest = directory / "manifest.json"
    arguments = [project, "--runtime", settings["runtime"], "--source-root", settings["source_root"],
                 "--env-file", settings["env_file"], "--state", str(state), "--env-output", str(exports),
                 "--manifest", str(manifest)]
    env = {"PATH": settings["node_home"] + "/bin:/usr/local/go/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
           "LANG": "C.UTF-8", "HOME": str(Path.home()), "TESTER_CHAT_NODE_BIN": "/usr/local/bin/node",
           "TESTER_LOCAL_SOURCE_MODE": "1", "GIT_TERMINAL_PROMPT": "0"}
    try:
        # Give the manager time to unwind its own temporary databases and
        # process groups before the outer controller has to stop the process.
        limit = budget()
        if limit < 120:
            raise ProcessFailure("Too little time remains for service startup and cleanup.")
        run_logged([sys.executable, str(Path(__file__).resolve()), str(limit - 90),
                    str(manager), "start", *arguments], home, directory / "start.log", limit, env=env)
        shas = json.loads(manifest.read_text())["source_commits"]
        if set(shas) != set(commits) - {"tester"} or any(
                sha != commits[name]["community_head"] for name, sha in shas.items()):
            raise ValueError("Local services and the reviewed community source revisions differ.")
        values = fixture_environment(exports)
        if "wallet" in commits:
            values.update(WALLET_REPO_PATH="/workspace/repositories/wallet",
                          WALLET_EXTENSION_PATH="/workspace/repositories/wallet")
        yield values, shas
    finally:
        try:
            if state.exists():
                run_logged([sys.executable, str(manager), "stop", *arguments], home, directory / "stop.log", 180, env=env)
        finally:
            exports.unlink(missing_ok=True)


def candidate_command(settings, workspace, home, commits, project, fixture):
    release = Path(settings["tester_home"]).resolve()
    node = Path(settings["node_home"]).resolve()
    candidate = "/workspace/repositories/tester"
    # No controller auth home, deployment env, GitHub config or Docker socket.
    command = sandbox_command({"command_root": str(node)}, workspace, home, commits,
                              ["python3", "/skill/scripts/maintenance_candidate.py", project],
                              writable=False, cwd=candidate)
    mounts = ["--tmpfs", "/sys", "--remount-ro", "/sys", "--tmpfs", "/run",
              "--tmpfs", candidate + "/manual",
              "--ro-bind", str(release / "node_modules"), candidate + "/node_modules",
              "--ro-bind", str(release / "browsers"), "/browsers",
              "--ro-bind", str(fixture), "/fixture.json",
              "--bind", str(workspace / "output"), "/results",
              "--setenv", "PATH", str(node / "bin") + ":/usr/local/bin:/usr/bin:/bin",
              "--setenv", "HOME", "/tmp/home", "--dir", "/tmp/home"]
    for path in ("/etc/fonts", "/etc/ld.so.cache", "/var/cache/fontconfig", "/etc/X11"):
        if Path(path).exists():
            mounts.extend(["--ro-bind", path, path])
    position = command.index("--chdir")
    command[position:position] = mounts
    return command


NODE_HOST_CASES = ("ND-API-004", "ND-API-035", "ND-API-036")


def node_sources_match(release, candidate):
    # Only the installed, reviewed tests may use Docker and the two real bots.
    # Other specs can have independent changes in the sandbox.
    def files(root):
        paths = {"playwright.config.ts", "playwright.safe.config.ts"}
        for prefix in ("shared", "products/node"):
            for file in (root / prefix).rglob("*"):
                if file.is_symlink():
                    raise ValueError("Cannot attest symlinked Node verification dependencies.")
                if file.is_file() and (not file.name.endswith(".spec.ts") or
                                       file.name in ("api.spec.ts", "notification-delivery.spec.ts")):
                    paths.add(str(file.relative_to(root)))
        return paths
    paths = files(release)
    if paths != files(candidate) or any((release / path).read_bytes() != (candidate / path).read_bytes()
                                        for path in paths):
        raise ValueError("Node privileged specs or helpers differ from the trusted Tester release.")


def failure_cases(path):
    """Include only bounded case identifiers and counts in maintenance reports."""
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 16 * 1024 * 1024:
            return ""
        data = json.loads(path.read_text())
        if not isinstance(data, dict) or not isinstance(data.get("cases"), list):
            return ""
        failed = [case for case in data["cases"] if isinstance(case, dict) and case.get("outcome") != "expected"]
        identifiers = sorted({key for case in failed if isinstance(case.get("case_ids"), list)
                              for key in case["case_ids"] if isinstance(key, str) and
                              re.fullmatch(r"[A-Z][A-Z0-9-]{0,29}-[0-9]{3}", key)})
        if failed:
            return f" {len(failed)} of {len(data['cases'])} cases need attention. " + ", ".join(identifiers[:8])
    except (OSError, ValueError):
        pass
    return ""


def trusted_node_checks(settings, workspace, private, values, timeout):
    release = Path(settings["tester_home"]).resolve()
    node_sources_match(release, workspace / "repositories/tester")
    if not re.fullmatch(r"tester_node_e2e_[a-f0-9]{16}", values.get("NODE_TEST_DATABASE", "")):
        raise ValueError("Node checks require the batch-specific disposable database.")
    if urlsplit(values.get("NODE_API_URL", "")).hostname != "127.0.0.1":
        raise ValueError("Node privileged checks require the local Node API.")
    runtime = private / "node-trusted"
    runtime.mkdir(mode=0o700)
    path = runtime / "node.json"
    env = {**values, "LANG": "C.UTF-8", "HOME": str(runtime),
           "PATH": settings["node_home"] + "/bin:/usr/local/bin:/usr/bin:/bin",
           "TESTER_LOCAL_SOURCE_MODE": "1", "TESTER_SCHEDULED_FULL": "1", "TEST_TITLE_LANG": "zh",
           "TESTER_ENV_FILE": settings["env_file"], "TEST_ENV": "local", "PWWORKERS": "1",
           "TESTER_RUNTIME_DIR": str(runtime), "TESTER_ANALYSIS_RESULTS_FILE": str(path)}
    argv = ["bash", "scripts/browser-runtime.sh", "node", "node_modules/@playwright/test/cli.js",
            "test", "--config=playwright.safe.config.ts",
            "--project=node", "--workers=1", "--grep", "|".join(NODE_HOST_CASES)]
    try:
        run_logged(argv, release, runtime / "playwright.log", min(timeout, 240), env=env)
    except ProcessFailure as error:
        raise ProcessFailure("Trusted Node database or notification checks failed. See node-trusted/playwright.log." + failure_cases(path),
                             error.returncode) from None
    cases = json.loads(path.read_text()).get("cases", [])
    if sorted(case.get("case_ids", []) for case in cases) != [[key] for key in NODE_HOST_CASES]:
        raise ValueError("Expected exactly the three installed Node fixture cases.")
    return path


def run_local(config, project, workspace, home, private, commits, changes, log, timeout):
    validate_scope(project, changes)
    settings = config["local_source"]
    missing = [key for key, ok in readiness(settings).items() if not ok]
    if missing:
        raise ValueError("Local verification prerequisites missing: " + ", ".join(missing))
    deadline = time.monotonic() + timeout

    def remaining():
        seconds = int(deadline - time.monotonic())
        if seconds <= 0:
            raise ProcessFailure("Local verification timed out.")
        return seconds

    dependencies = workspace / "repositories/tester/node_modules"
    manual = dependencies.with_name("manual")
    manual.mkdir(exist_ok=False)
    dependencies.mkdir(exist_ok=False)
    fixture = private / ("fixture-" + project + ".json")
    try:
        with services(settings, project, commits, private, remaining) as (values, shas):
            trusted = None
            if project == "node" and settings.get("trusted_node_checks"):
                trusted = trusted_node_checks(settings, workspace, private, values, remaining())
                values["TESTER_HOST_VERIFIED_CASES"] = "|".join(NODE_HOST_CASES)
            with fixture.open("x") as stream:
                os.fchmod(stream.fileno(), 0o600)
                json.dump(values, stream)
            command = candidate_command(settings, workspace, home, commits, project, fixture)
            try:
                receipt = run_logged(command, workspace, log, remaining())
            except ProcessFailure as error:
                raise ProcessFailure(f"{project} Playwright verification failed. See {log.name}." +
                                     failure_cases(workspace / "output" / (project + ".json")),
                                     error.returncode) from None
            if trusted:
                receipt["trusted_node_cases"] = list(NODE_HOST_CASES)
            receipt["source_commits"] = shas or {project: commits[project]["head"]}
            return receipt
    finally:
        fixture.unlink(missing_ok=True)
        dependencies.rmdir()
        manual.rmdir()


if __name__ == "__main__":
    import runpy
    import signal

    def stop_startup(signum, frame):
        raise TimeoutError("Tester service startup exceeded the verification budget.")

    seconds = int(sys.argv[1])
    sys.argv = sys.argv[2:]
    sys.path.insert(0, str(Path(sys.argv[0]).parent))
    signal.signal(signal.SIGALRM, stop_startup)
    signal.alarm(seconds)
    runpy.run_path(sys.argv[0], run_name="__main__")
