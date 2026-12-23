"""Bounded child processes and a Linux filesystem sandbox for repository work."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import time


class ProcessFailure(RuntimeError):
    def __init__(self, reason, returncode=None):
        super().__init__(reason)
        self.returncode = returncode


class AgentFailure(ProcessFailure):
    def __init__(self, code, reason, returncode=None):
        super().__init__(reason, returncode)
        self.code = code


def agent_failure(error, log):
    """Classify a provider blocker without copying private response text into state."""
    with log.open("rb") as stream:
        stream.seek(max(0, log.stat().st_size - 65536))
        tail = stream.read(65536).decode("utf-8", errors="replace").lower()
    if any(term in tail for term in ("没有有效权益", "额度已用尽", "消费限额已用尽", "api token 消费限额", "insufficient_quota", "quota exhausted", "billing_hard_limit")):
        return AgentFailure("model-entitlement", "The configured model account has no usable entitlement or quota.", error.returncode)
    if any(term in tail for term in ("401 unauthorized", "invalid_api_key", "authentication_error")):
        return AgentFailure("model-authentication", "The configured model authentication was rejected.", error.returncode)
    if any(term in tail for term in ("403 forbidden", "permission_denied", "model_not_found")):
        return AgentFailure("model-access", "The configured model or provider denied access.", error.returncode)
    if any(term in tail for term in ("429 too many requests", "rate_limit_exceeded")):
        return AgentFailure("model-rate-limit", "The model provider rate limited this invocation.", error.returncode)
    return error


def run_logged(argv, cwd, log, timeout, *, stdin=None, env=None, max_log_bytes=8 * 1024 * 1024):
    """Keep complete bounded logs private, and terminate the entire process group."""
    log.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    started = time.monotonic()
    descriptor = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as output:
        with subprocess.Popen(argv, cwd=cwd, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                              stdout=output, stderr=subprocess.STDOUT, env=env, start_new_session=True) as process:
            try:
                if stdin is not None:
                    process.stdin.write(stdin.encode())
                    process.stdin.close()
                while process.poll() is None:
                    if time.monotonic() - started > timeout:
                        raise ProcessFailure("Process exceeded its configured time budget.")
                    if os.fstat(output.fileno()).st_size > max_log_bytes:
                        raise ProcessFailure("Process exceeded its private log budget.")
                    time.sleep(0.1)
                if os.fstat(output.fileno()).st_size > max_log_bytes:
                    raise ProcessFailure("Process exceeded its private log budget.")
                if process.returncode:
                    raise ProcessFailure(f"Process returned exit code {process.returncode}.", process.returncode)
            except BaseException:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                raise
            finally:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
    return {"exit_code": 0, "duration_seconds": round(time.monotonic() - started, 3), "log": log.name}


def prepare_agent_home(config, directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    auth = Path(config["auth_file"]).expanduser()
    if auth.is_symlink() or auth.stat().st_mode & 0o077:
        raise ValueError("Codex authentication must be a private regular file.")
    value = json.loads(auth.read_text())
    if not isinstance(value, dict) or not value.get("OPENAI_API_KEY") and not value.get("tokens"):
        raise ValueError("Codex authentication is unavailable.")
    # The optional deployment endpoint is consumed by maintenance.py and
    # written into config.toml. Keep it out of Codex's native auth.json copy.
    value.pop("url", None)
    target = directory / "auth.json"
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        json.dump(value, stream)
    settings = ["approval_policy = \"never\"", "sandbox_mode = \"workspace-write\""]
    if config.get("model"):
        settings.append("model = " + json.dumps(config["model"]))
    if config.get("reasoning_effort"):
        settings.append("model_reasoning_effort = " + json.dumps(config["reasoning_effort"]))
    if config.get("provider_url"):
        settings.extend([
            "model_provider = \"tester_maintenance\"", "[model_providers.tester_maintenance]",
            "name = \"Tester maintenance model provider\"",
            "base_url = " + json.dumps(config["provider_url"]),
            "wire_api = \"responses\"", "requires_openai_auth = true",
        ])
    settings_file = directory / "config.toml"
    settings_file.write_text("\n".join(settings) + "\n")
    settings_file.chmod(0o600)


def sandbox_command(config, workspace, agent_home, repositories, argv, *, writable=False, cwd="/workspace", writable_repositories=None):
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise ValueError("Linux bubblewrap is required for agent and verification execution.")
    command = [bwrap, "--die-with-parent", "--new-session", "--unshare-all", "--share-net", "--clearenv", "--cap-drop", "ALL"]
    for path in ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc/ssl", "/etc/ca-certificates",
                 "/etc/resolv.conf", "/etc/hosts", "/etc/nsswitch.conf", "/etc/passwd", "/etc/group"):
        if Path(path).exists():
            command.extend(["--ro-bind", path, path])
    command_root = Path(config["command_root"]).expanduser().resolve()
    if not str(command_root).startswith("/usr/"):
        command.extend(["--ro-bind", str(command_root), str(command_root)])
    command.extend(["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/home",
                    "--dir", "/home/agent", "--bind", str(agent_home), "/home/agent/.codex",
                    "--bind" if writable else "--ro-bind", str(workspace), "/workspace",
                    "--ro-bind", str(Path(__file__).resolve().parents[1]), "/skill"])
    # Git metadata stays read-only even when the model can edit source files.
    for name in repositories:
        if writable and writable_repositories is not None and name not in writable_repositories:
            source = workspace / "repositories" / name
            command.extend(["--ro-bind", str(source), f"/workspace/repositories/{name}"])
        metadata = workspace / "repositories" / name / ".git"
        command.extend(["--ro-bind", str(metadata), f"/workspace/repositories/{name}/.git"])
    for key, value in {
        "HOME": "/home/agent", "CODEX_HOME": "/home/agent/.codex",
        "PATH": "/usr/local/bin:/usr/bin:/bin:/usr/local/go/bin",
        "LANG": "C.UTF-8", "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0",
        "NPM_CONFIG_REGISTRY": "https://registry.npmmirror.com", "PIP_INDEX_URL": "https://pypi.tuna.tsinghua.edu.cn/simple",
        "UV_DEFAULT_INDEX": "https://pypi.tuna.tsinghua.edu.cn/simple",
    }.items():
        command.extend(["--setenv", key, value])
    command.extend(["--chdir", cwd, "--", *argv])
    return command


def run_agent(config, workspace, private, repositories, phase, prompt, timeout, *, writable_repositories=None):
    home = private / (phase + "-codex-home")
    try:
        prepare_agent_home(config, home)
        output = workspace / "output" / (phase + ".json")
        output.parent.mkdir(mode=0o700, exist_ok=True)
        # The controller already places Codex inside the outer bubblewrap
        # filesystem and capability boundary. Asking Codex to create a second
        # Linux user namespace here fails on hosts that disallow nested uid
        # mappings, producing a misleading `setting up uid map` blocker. Keep
        # the outer boundary authoritative and disable only the inner Codex
        # sandbox.
        argv = [config["command"], "exec", "--ephemeral", "--ignore-rules", "--skip-git-repo-check",
                "--json", "--sandbox", "danger-full-access",
                "--output-schema", "/skill/references/maintenance-result.schema.json",
                "--output-last-message", "/workspace/output/" + output.name, "-"]
        # The CLI writes its own final-response file, so only output/ is writable in analysis mode.
        command = sandbox_command(config, workspace, home, repositories, argv, writable=phase == "repair",
                                  writable_repositories=writable_repositories)
        if phase != "repair":
            position = command.index("--chdir")
            command[position:position] = ["--bind", str(output.parent), "/workspace/output"]
        log = private / (phase + ".log")
        try:
            receipt = run_logged(command, workspace, log, timeout, stdin=prompt)
        except ProcessFailure as error:
            raise agent_failure(error, log) from None
        if output.is_symlink() or not output.is_file() or output.stat().st_size > 128 * 1024:
            raise ValueError("Codex did not produce a bounded regular JSON result.")
        return json.loads(output.read_text()), receipt
    finally:
        # Each process receives a temporary credential copy. Do not retain it with the run evidence.
        shutil.rmtree(home, ignore_errors=True)
