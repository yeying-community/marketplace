#!/usr/bin/env python3
"""Supervise a local foreground process against Project's Agent run state."""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
import signal
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import project_api


class SupervisorError(RuntimeError):
    pass


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def command_digest(command: list[str]) -> str:
    raw = json.dumps(command, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _ps_rows() -> list[tuple[int, int, str]]:
    result = subprocess.run(
        ["ps", "-axo", "pid=,pgid=,stat="],
        check=False,
        capture_output=True,
        text=True,
        timeout=5,
    )
    if result.returncode != 0:
        raise SupervisorError("无法读取本机进程组状态")
    rows: list[tuple[int, int, str]] = []
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) != 3:
            continue
        try:
            rows.append((int(fields[0]), int(fields[1]), fields[2]))
        except ValueError:
            continue
    return rows


def session_members(session_id: int) -> list[int]:
    members = []
    for pid, pgid, process_state in _ps_rows():
        if pgid != session_id or process_state.startswith("Z"):
            continue
        try:
            if os.getsid(pid) == session_id:
                members.append(pid)
        except (ProcessLookupError, PermissionError, OSError):
            continue
    return members


def process_start_token(pid: int) -> str | None:
    proc_stat = Path(f"/proc/{pid}/stat")
    try:
        raw = proc_stat.read_text(encoding="utf-8")
        # The parenthesized command can contain spaces and closing parentheses.
        fields_after_command = raw[raw.rfind(")") + 2 :].split()
        return f"linux:{fields_after_command[19]}"
    except (OSError, IndexError):
        pass

    result = subprocess.run(
        ["ps", "-o", "lstart=", "-p", str(pid)],
        check=False,
        capture_output=True,
        text=True,
        timeout=5,
    )
    value = result.stdout.strip()
    return f"ps:{value}" if result.returncode == 0 and value else None


def process_command_digest(pid: int) -> str | None:
    proc_cmdline = Path(f"/proc/{pid}/cmdline")
    try:
        raw = proc_cmdline.read_bytes()
        if raw:
            return hashlib.sha256(raw).hexdigest()
    except OSError:
        pass

    result = subprocess.run(
        ["ps", "-o", "command=", "-p", str(pid)],
        check=False,
        capture_output=True,
        text=True,
        timeout=5,
    )
    value = result.stdout.strip()
    return hashlib.sha256(value.encode("utf-8")).hexdigest() if result.returncode == 0 and value else None


def process_identity(pid: int) -> dict[str, Any] | None:
    try:
        pgid = os.getpgid(pid)
        session_id = os.getsid(pid)
    except (ProcessLookupError, PermissionError, OSError):
        return None
    return {
        "pid": pid,
        "pgid": pgid,
        "session_id": session_id,
        "start_token": process_start_token(pid),
        "process_command_sha256": process_command_digest(pid),
    }


def identity_matches(saved: dict[str, Any]) -> bool:
    pid = int(saved.get("pid", 0))
    if pid <= 1 or int(saved.get("pgid", 0)) != pid or int(saved.get("session_id", 0)) != pid:
        return False
    current = process_identity(pid)
    if current is None or current["pgid"] != pid or current["session_id"] != pid:
        return False
    expected_start = saved.get("start_token")
    expected_command = saved.get("process_command_sha256")
    if not expected_start or not expected_command:
        return False
    return current["start_token"] == expected_start and current["process_command_sha256"] == expected_command


def terminate_session(session_id: int, *, grace_seconds: float, saved_identity: dict[str, Any] | None = None) -> bool:
    """Stop a process session created by this supervisor, escalating after grace."""
    members = session_members(session_id)
    if not members:
        return True
    if saved_identity is not None:
        if int(saved_identity.get("pid", 0)) != session_id or not identity_matches(saved_identity):
            # The original leader may have exited while descendants remain.
            # That session ID cannot be reused while the session still exists.
            leader_alive = session_id in members
            if leader_alive or not members:
                raise SupervisorError("保存的进程身份与当前进程不匹配，拒绝发送信号")

    try:
        os.killpg(session_id, signal.SIGTERM)
    except ProcessLookupError:
        return True
    except PermissionError as exc:
        raise SupervisorError("没有权限停止受监督的本机进程组") from exc

    deadline = time.monotonic() + grace_seconds
    while time.monotonic() < deadline:
        if not session_members(session_id):
            return True
        time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))

    if session_members(session_id):
        try:
            os.killpg(session_id, signal.SIGKILL)
        except ProcessLookupError:
            return True
        except PermissionError as exc:
            raise SupervisorError("没有权限强制结束受监督的本机进程组") from exc

    deadline = time.monotonic() + max(1.0, grace_seconds)
    while time.monotonic() < deadline:
        if not session_members(session_id):
            return True
        time.sleep(0.05)
    return not session_members(session_id)


def acquire_lock(state_path: Path):
    lock_path = state_path.with_name(state_path.name + ".supervisor.lock")
    if lock_path.is_symlink():
        raise SupervisorError("监督器锁文件不能是符号链接")
    lock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    flags = os.O_CREAT | os.O_RDWR
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(lock_path, flags, 0o600)
    os.chmod(lock_path, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        os.close(descriptor)
        raise SupervisorError("该运行已有监督器在工作，拒绝启动第二个命令") from exc
    return descriptor


def inspect_project_run(
    config: dict[str, str], task_id: int, run_id: int, *, timeout: float = 5,
) -> dict[str, Any]:
    data = project_api.request_api(
        config,
        "GET",
        "/api/project/execution/one",
        {"task_id": task_id},
        profile="agent",
        timeout=timeout,
    )
    if not isinstance(data, dict):
        raise SupervisorError("Project 执行接口返回格式无效")
    automation = data.get("automation")
    runs = data.get("runs")
    if not isinstance(automation, dict) or not isinstance(runs, list):
        raise SupervisorError("Project 执行数据缺少自动化状态或运行列表")
    run = next((item for item in runs if isinstance(item, dict) and int(item.get("id", 0)) == run_id), None)
    if run is None:
        raise SupervisorError("Project 已不再返回当前运行")
    revision = int(automation.get("revision", 0))
    run_revision = int(run.get("task_revision", 0))
    status = str(run.get("status", ""))
    paused = bool(automation.get("paused"))
    if paused:
        return {"stop": True, "reason": "project_paused", "revision": revision, "run_revision": run_revision, "status": status}
    if revision != run_revision:
        return {"stop": True, "reason": "task_revision_changed", "revision": revision, "run_revision": run_revision, "status": status}
    if status != "running":
        return {"stop": True, "reason": "run_" + (status or "status_unknown"), "revision": revision, "run_revision": run_revision, "status": status}
    return {"stop": False, "revision": revision, "run_revision": run_revision, "status": status}


def save_supervisor_state(state_path: Path, state: dict[str, Any], **changes: Any) -> None:
    supervisor = state.setdefault("supervisor", {})
    supervisor.update(changes)
    supervisor["updated_at"] = utc_now()
    project_api.write_execution_state(state_path, state)


def stop_child(process: subprocess.Popen[Any], identity: dict[str, Any], grace_seconds: float) -> bool:
    stopped = terminate_session(process.pid, grace_seconds=grace_seconds, saved_identity=identity)
    if not stopped:
        return False
    try:
        process.wait(timeout=max(1.0, grace_seconds + 1.0))
    except subprocess.TimeoutExpired:
        return False
    return True


def run_supervisor(args: argparse.Namespace) -> int:
    state_path = Path(os.path.abspath(project_api.execution_state_path(args.run_id, args.state).expanduser()))
    lock_descriptor = acquire_lock(state_path)
    try:
        state = project_api.read_execution_state(state_path)
        if int(state.get("task_id", 0)) != args.task_id or int(state.get("run_id", 0)) != args.run_id:
            raise SupervisorError("运行状态文件与指定的任务或运行 ID 不匹配")
        secret = state.get("run_secret")
        if not isinstance(secret, str) or not secret:
            raise SupervisorError("运行状态文件没有有效的 run_secret")
        if not args.command:
            raise SupervisorError("必须在 -- 后提供要监督的前台命令")
        command = args.command[1:] if args.command and args.command[0] == "--" else args.command
        if not command:
            raise SupervisorError("监督命令不能为空")
        prior = state.get("supervisor")
        if isinstance(prior, dict) and prior.get("status") in {"starting", "running", "stopping"}:
            pid = int(prior.get("pid", 0))
            if pid > 1:
                stopped = terminate_session(
                    pid,
                    grace_seconds=args.stop_grace,
                    saved_identity=prior,
                )
                if not stopped:
                    raise SupervisorError("重启恢复后仍有本机进程存活，拒绝重新启动命令")
            save_supervisor_state(state_path, state, status="recovered_stopped", stop_reason="supervisor_restarted")
            print(json.dumps({"status": "recovered_stopped", "relaunched": False}, ensure_ascii=False))
            return 75

        config = project_api.load_config(args.config)
        current = inspect_project_run(config, args.task_id, args.run_id)
        if current["stop"]:
            save_supervisor_state(state_path, state, status="not_started", stop_reason=current["reason"])
            print(json.dumps({"status": "not_started", "reason": current["reason"]}, ensure_ascii=False))
            return 75

        process = subprocess.Popen(command, start_new_session=True)
        identity = process_identity(process.pid)
        if identity is None:
            # The command may have exited before ps could inspect it. Do not
            # record a guessed process identity or start another command.
            return_code = process.wait()
            members = session_members(process.pid)
            if members and not terminate_session(process.pid, grace_seconds=args.stop_grace):
                save_supervisor_state(
                    state_path,
                    state,
                    status="stop_failed",
                    exit_code=return_code,
                    stop_reason="leader_exited_descendants_remain",
                    process_group_exited=False,
                )
                return 70
            save_supervisor_state(
                state_path,
                state,
                status="completed",
                exit_code=return_code,
                stop_reason="process_exited_before_registration",
                process_group_exited=True,
            )
            return return_code

        supervisor_id = uuid.uuid4().hex
        try:
            save_supervisor_state(
                state_path,
                state,
                **identity,
                supervisor_id=supervisor_id,
                command_sha256=command_digest(command),
                started_at=utc_now(),
                status="running",
                stop_reason=None,
                last_project_check_at=utc_now(),
            )
        except BaseException:
            try:
                stop_child(process, identity, args.stop_grace)
            except BaseException:
                pass
            raise
        last_success = time.monotonic()
        stop_requested: dict[str, int] = {}
        previous_handlers: dict[int, Any] = {}

        def handle_signal(signum, _frame):
            stop_requested["signal"] = signum

        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            previous_handlers[signum] = signal.signal(signum, handle_signal)

        try:
            while True:
                if stop_requested:
                    signum = stop_requested["signal"]
                    save_supervisor_state(state_path, state, status="stopping", stop_reason=f"local_signal_{signum}")
                    stopped = stop_child(process, identity, args.stop_grace)
                    save_supervisor_state(
                        state_path,
                        state,
                        status="interrupted" if stopped else "stop_failed",
                        stop_reason=f"local_signal_{signum}",
                        process_group_exited=stopped,
                    )
                    return 128 + signum

                return_code = process.poll()
                if return_code is not None:
                    # Clean up descendants that remain in the session after
                    # the leader returns. They were created under this command.
                    members = session_members(process.pid)
                    if members:
                        stopped = terminate_session(process.pid, grace_seconds=args.stop_grace, saved_identity=identity)
                        if not stopped:
                            save_supervisor_state(state_path, state, status="stop_failed", exit_code=return_code, stop_reason="leader_exited_descendants_remain")
                            return 70
                    save_supervisor_state(
                        state_path,
                        state,
                        status="completed",
                        exit_code=return_code,
                        process_group_exited=True,
                        stop_reason=None,
                    )
                    return return_code

                try:
                    remaining = max(0.1, args.control_timeout - (time.monotonic() - last_success))
                    current = inspect_project_run(
                        config,
                        args.task_id,
                        args.run_id,
                        timeout=min(5.0, remaining),
                    )
                except Exception as exc:  # bounded fail-closed control-plane outage
                    if time.monotonic() - last_success >= args.control_timeout:
                        reason = "project_control_unavailable"
                        save_supervisor_state(state_path, state, status="stopping", stop_reason=reason)
                        stopped = stop_child(process, identity, args.stop_grace)
                        save_supervisor_state(
                            state_path,
                            state,
                            status="control_unavailable" if stopped else "stop_failed",
                            stop_reason=reason,
                            process_group_exited=stopped,
                            last_control_error=type(exc).__name__,
                        )
                        print(json.dumps({"status": "control_unavailable", "process_group_exited": stopped}, ensure_ascii=False))
                        return 78
                    time.sleep(min(args.poll_interval, max(0.0, args.control_timeout - (time.monotonic() - last_success))))
                    continue

                last_success = time.monotonic()
                save_supervisor_state(
                    state_path,
                    state,
                    last_project_check_at=utc_now(),
                    observed_revision=current["revision"],
                    observed_run_status=current["status"],
                )
                if current["stop"]:
                    reason = current["reason"]
                    save_supervisor_state(state_path, state, status="stopping", stop_reason=reason)
                    stopped = stop_child(process, identity, args.stop_grace)
                    save_supervisor_state(
                        state_path,
                        state,
                        status="stopped_by_project" if stopped else "stop_failed",
                        stop_reason=reason,
                        process_group_exited=stopped,
                        stopped_at=utc_now(),
                    )
                    print(json.dumps({"status": "stopped_by_project", "reason": reason, "process_group_exited": stopped}, ensure_ascii=False))
                    return 75 if stopped else 70
                time.sleep(args.poll_interval)
        except BaseException:
            try:
                if session_members(process.pid):
                    stopped = stop_child(process, identity, args.stop_grace)
                    save_supervisor_state(
                        state_path,
                        state,
                        status="interrupted" if stopped else "stop_failed",
                        stop_reason="supervisor_exception",
                        process_group_exited=stopped,
                    )
            except BaseException:
                # Preserve the original failure. The prior state remains a
                # recovery marker for the next supervisor invocation.
                pass
            raise
        finally:
            for signum, previous_handler in previous_handlers.items():
                signal.signal(signum, previous_handler)
    finally:
        os.close(lock_descriptor)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="按 Project 运行状态监督本机前台命令")
    parser.add_argument("--config", help="Project TOML 配置文件")
    parser.add_argument("--task-id", type=int, required=True)
    parser.add_argument("--run-id", type=int, required=True)
    parser.add_argument("--state", type=Path, help="运行密钥状态文件，默认 .project/run-<run-id>.json")
    parser.add_argument("--poll-interval", type=float, default=5.0)
    parser.add_argument("--control-timeout", type=float, default=30.0)
    parser.add_argument("--stop-grace", type=float, default=5.0)
    parser.add_argument("command", nargs=argparse.REMAINDER, help="-- 后面的本机前台命令及参数")
    args = parser.parse_args()
    if args.task_id <= 0 or args.run_id <= 0:
        parser.error("task-id 和 run-id 必须为正整数")
    if args.poll_interval < 0.1 or args.control_timeout < args.poll_interval or args.stop_grace < 0.1:
        parser.error("轮询间隔至少 0.1 秒，控制超时需不少于轮询间隔，停止宽限期至少 0.1 秒")
    return args


def main() -> int:
    args = build_parser()
    try:
        return run_supervisor(args)
    except (SupervisorError, project_api.ProjectApiError, OSError, subprocess.SubprocessError) as exc:
        print(f"Project execution supervisor: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
