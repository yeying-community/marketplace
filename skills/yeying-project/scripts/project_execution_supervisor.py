#!/usr/bin/env python3
"""Supervise a local foreground process against Project's Agent run state."""

from __future__ import annotations

import argparse
import datetime as dt
import copy
import hashlib
import json
import math
import os
import signal
import queue
import subprocess
import sys
import time
import threading
import uuid
from pathlib import Path
from typing import Any

import project_api
import project_execution_observation as observation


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
        if process_state.startswith("Z"):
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

    def signal_groups(signum: int) -> None:
        groups = set()
        for pid in session_members(session_id):
            try:
                if os.getsid(pid) == session_id:
                    groups.add(os.getpgid(pid))
            except ProcessLookupError:
                continue
        for group in groups:
            if group <= 1 or group == os.getpgrp():
                raise SupervisorError("受监督进程组身份无效，拒绝向调用者发送信号")
            try:
                os.killpg(group, signum)
            except ProcessLookupError:
                continue
            except PermissionError as exc:
                raise SupervisorError("没有权限停止受监督的本机进程组") from exc

    signal_groups(signal.SIGTERM)

    deadline = time.monotonic() + grace_seconds
    while time.monotonic() < deadline:
        if not session_members(session_id):
            return True
        time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))

    if session_members(session_id):
        signal_groups(signal.SIGKILL)

    deadline = time.monotonic() + max(1.0, grace_seconds)
    while time.monotonic() < deadline:
        if not session_members(session_id):
            return True
        time.sleep(0.05)
    return not session_members(session_id)


def acquire_lock(state_path: Path):
    try:
        return project_api.acquire_execution_lock(state_path)
    except project_api.ProjectApiError as exc:
        raise SupervisorError(str(exc)) from exc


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
    run = next((item for item in runs if isinstance(item, dict)
                and type(item.get("id")) is int and item["id"] == run_id), None)
    if run is None:
        raise SupervisorError("Project 已不再返回当前运行")
    if (type(automation.get("revision")) is not int or automation["revision"] < 1
            or type(run.get("task_revision")) is not int or run["task_revision"] < 1
            or not isinstance(run.get("capabilities", {}), dict)
            or not isinstance(run.get("capabilities", {}).get("budget", {}), dict)):
        raise SupervisorError("Project 返回的运行版本或预算能力格式无效")
    if run.get("process_exit_reported_at"):
        raise SupervisorError("Project 已收到本机退出回执，拒绝重新启动命令")
    revision = automation["revision"]
    run_revision = run["task_revision"]
    status = str(run.get("status", ""))
    paused = bool(automation.get("paused"))
    result = {"stop": False, "revision": revision, "run_revision": run_revision, "status": status,
              "budget": run.get("capabilities", {}).get("budget", {})}
    if paused:
        result.update(stop=True, reason="project_paused")
    elif revision != run_revision:
        result.update(stop=True, reason="task_revision_changed")
    elif status != "running":
        result.update(stop=True, reason={"cancelled": "run_cancelled", "expired": "run_expired"}.get(status, "run_state_changed"))
    if run.get("expires_at") and data.get("server_time"):
        try:
            expires = dt.datetime.fromisoformat(run["expires_at"].replace("Z", "+00:00"))
            server = dt.datetime.fromisoformat(data["server_time"].replace("Z", "+00:00"))
            if expires.tzinfo is None or server.tzinfo is None:
                raise ValueError("missing timezone")
            result["remaining_seconds"] = (expires - server).total_seconds()
        except (AttributeError, TypeError, ValueError) as exc:
            raise SupervisorError("Project 返回的服务端时间或截止时间格式无效") from exc
    elif result["budget"].get("enabled"):
        raise SupervisorError("预算运行缺少服务端时间或截止时间，拒绝启动")
    return result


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


def start_request(function):
    """Network threads never modify state and cannot delay local stop checks."""
    result = queue.Queue(maxsize=1)

    def run():
        try:
            result.put((True, function()))
        except BaseException as exc:
            result.put((False, exc))

    threading.Thread(target=run, daemon=True, name="project-control-request").start()
    return result


def observation_request(config, state, payload, timeout):
    return project_api.request_api(config, "POST", "/api/project/execution/observe", {
        "task_id": state["task_id"], "run_id": state["run_id"], "observation": payload,
    }, profile="agent", extra_headers={"X-YY-Observation-Secret": state["observation_secret"]}, timeout=timeout)


def bounded_flush(config, state_path, state, *, timeout=5.0):
    deadline = time.monotonic() + timeout
    while state.get("observation_outbox"):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise observation.ObservationError("观察上传超时，待发送回执已保留")
        payload = copy.deepcopy(state["observation_outbox"][0])
        snapshot = copy.deepcopy(state)
        result = start_request(lambda: observation_request(config, snapshot, payload, remaining))
        try:
            success, value = result.get(timeout=remaining)
        except queue.Empty:
            raise observation.ObservationError("观察上传超时，待发送回执已保留") from None
        if not success:
            raise observation.ObservationError(observation.redact(value, state)) from None
        observation.accept_observation(state_path, state, payload, value)


def finish_local(args, state_path, state, *, status, reason, stopped, exit_code=None, monitor=None, config=None):
    # No network call or state write is allowed to precede actual process stop.
    if reason != "process_completed":
        state["run_secret"] = None
    save_supervisor_state(state_path, state, status=status, stop_reason=reason,
                          process_group_exited=stopped, exit_code=exit_code, stopped_at=utc_now())
    receipt_pending = False
    if state.get("observation_secret"):
        usage, final = None, False
        if monitor is not None:
            try:
                usage = monitor.sample()
                final = monitor.final and stopped is True
            except observation.ObservationError:
                usage = monitor.previous or None
        if final and usage is not None:
            usage = {metric: usage.get(metric) for metric in observation.METRICS}
        observation.queue_observation(state_path, state, usage=usage, usage_final=final, stop={
            "reason": reason, "host_interrupt": "unavailable", "process_group_exited": stopped,
            "exit_code": exit_code,
        })
        try:
            if config is None:
                config = project_api.load_config(args.config)
            bounded_flush(config, state_path, state)
        except (project_api.ProjectApiError, observation.ObservationError, OSError) as exc:
            receipt_pending = True
            save_supervisor_state(state_path, state, receipt_delivery="pending", receipt_error=type(exc).__name__)
        else:
            save_supervisor_state(state_path, state, receipt_delivery="uploaded")
    print(json.dumps({"status": status, "reason": reason, "process_group_exited": stopped,
                      "receipt_pending": receipt_pending}, ensure_ascii=False))


def run_supervisor(args: argparse.Namespace) -> int:
    state_path = Path(os.path.abspath(project_api.execution_state_path(args.run_id, args.state).expanduser()))
    lock_descriptor = acquire_lock(state_path)
    process = None
    identity = None
    state = {}
    previous_handlers = {}
    try:
        state = project_api.read_execution_state(state_path)
        project_api.validate_execution_binding(state, args.task_id, args.run_id)
        prior = state.get("supervisor")
        if isinstance(prior, dict) and (prior.get("launch_attempted") or prior.get("pid")):
            if prior.get("status") in {"starting", "running", "stopping", "stop_failed"}:
                pid = int(prior.get("pid", 0))
                if pid <= 1:
                    raise SupervisorError("旧运行曾尝试启动但缺少可核验的进程身份，拒绝重放命令，请检查原执行器")
                stopped = terminate_session(pid, grace_seconds=args.stop_grace, saved_identity=prior)
                finish_local(args, state_path, state, status="recovered_stopped" if stopped else "stop_failed",
                             reason="supervisor_restarted", stopped=stopped)
                return 75 if stopped else 70
            if state.get("observation_outbox") and state.get("observation_secret"):
                try:
                    bounded_flush(project_api.load_config(args.config), state_path, state)
                except (project_api.ProjectApiError, observation.ObservationError, OSError):
                    pass
            print(json.dumps({"status": prior.get("status"), "relaunched": False,
                              "receipt_pending": bool(state.get("observation_outbox"))}, ensure_ascii=False))
            return 75
        pending_observations = state.get("observation_outbox") or []
        if not isinstance(pending_observations, list):
            raise SupervisorError("本地观察待发送队列格式无效")
        if state.get("observation_process_exited") or any(
                isinstance(payload, dict) and isinstance(payload.get("stop"), dict)
                and payload["stop"].get("process_group_exited") is True for payload in pending_observations):
            raise SupervisorError("该运行已有退出回执，拒绝重新启动命令")
        if not isinstance(state.get("run_secret"), str) or not state["run_secret"]:
            raise SupervisorError("运行状态文件没有有效的 run_secret")
        command = args.command[1:] if args.command and args.command[0] == "--" else args.command
        if not command:
            raise SupervisorError("必须在 -- 后提供要监督的前台命令")
        config = project_api.load_config(args.config)
        first_request_at = time.monotonic()
        current = inspect_project_run(config, args.task_id, args.run_id)
        budget = current.get("budget") or {}
        if budget.get("enabled") and not state.get("observation_secret"):
            raise SupervisorError("预算运行缺少独立观察凭据，拒绝降级执行")
        if current["stop"]:
            finish_local(args, state_path, state, status="not_started", reason=current["reason"],
                         stopped=True, config=config)
            return 75
        required = tuple(metric for limit, metric in (("max_total_tokens", "total_tokens"),
                         ("max_cost_microusd", "cost_microusd")) if budget.get("limits", {}).get(limit) is not None)
        monitor = observation.UsageMonitor(getattr(args, "usage_file", None), args.task_id, args.run_id,
            timeout=getattr(args, "usage_timeout", 30.0), required=required,
            previous=state.get("observation_local_usage"))
        run_limits = budget.get("run_limits") or {}
        deadline = None
        deadline_reason = "budget_runtime" if budget.get("deadline_source") == "task_runtime" else "run_expired"

        def shorten_deadline(snapshot, requested_at):
            nonlocal deadline
            remaining = snapshot.get("remaining_seconds")
            if remaining is not None:
                candidate = requested_at + max(0.0, remaining)
                deadline = candidate if deadline is None else min(deadline, candidate)

        def usage_reason(usage):
            for metric, reason in (("total_tokens", "budget_tokens"), ("cost_microusd", "budget_cost")):
                limit = run_limits.get(metric)
                if limit is not None and usage is not None and usage.get(metric) is not None and usage[metric] >= limit:
                    return reason
            return None

        shorten_deadline(current, first_request_at)
        try:
            usage = monitor.sample()
            if monitor.final:
                raise observation.ObservationError("已完成结算的用量文件不能用于启动命令")
        except observation.ObservationError:
            finish_local(args, state_path, state, status="not_started", reason="usage_unavailable",
                         stopped=True, monitor=monitor, config=config)
            return 78
        reason = usage_reason(usage)
        if reason or (deadline is not None and time.monotonic() >= deadline):
            finish_local(args, state_path, state, status="not_started", reason=reason or deadline_reason,
                         stopped=True, monitor=monitor, config=config)
            return 75
        if usage is not None and state.get("observation_secret"):
            observation.queue_observation(state_path, state, usage=usage)
        stop_requested = {}

        def handle_signal(signum, _frame):
            stop_requested["signal"] = signum

        # Keep termination signals pending while the new child is registered.
        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            previous_handlers[signum] = signal.signal(signum, handle_signal)
        save_supervisor_state(state_path, state, status="starting", launch_attempted=True,
                              supervisor_id=uuid.uuid4().hex, command_sha256=command_digest(command), started_at=utc_now())
        if stop_requested:
            finish_local(args, state_path, state, status="not_started", reason="local_signal",
                         stopped=True, monitor=monitor, config=config)
            return 128 + stop_requested["signal"]
        process = subprocess.Popen(command, start_new_session=True)
        identity = process_identity(process.pid)
        if identity is None:
            return_code = process.wait()
            stopped = terminate_session(process.pid, grace_seconds=args.stop_grace)
            finish_local(args, state_path, state, status="completed" if stopped else "stop_failed",
                         reason="process_completed", stopped=stopped, exit_code=return_code, monitor=monitor, config=config)
            return return_code if stopped else 70
        save_supervisor_state(state_path, state, **identity, status="running", last_project_check_at=utc_now())
        last_success = time.monotonic()
        next_control, next_usage = last_success, last_success
        inflight = None
        while True:
            now = time.monotonic()
            reason, result_code, status = None, 75, "stopped_by_project"
            if stop_requested:
                reason, result_code, status = "local_signal", 128 + stop_requested["signal"], "interrupted"
            elif deadline is not None and now >= deadline:
                reason = deadline_reason
            elif now - last_success >= args.control_timeout:
                reason, result_code, status = "project_control_unavailable", 78, "control_unavailable"
            else:
                return_code = process.poll()
                if return_code is not None:
                    stopped = terminate_session(process.pid, grace_seconds=args.stop_grace, saved_identity=identity)
                    finish_local(args, state_path, state, status="completed" if stopped else "stop_failed",
                                 reason="process_completed", stopped=stopped, exit_code=return_code, monitor=monitor, config=config)
                    return return_code if stopped else 70
                if now >= next_usage:
                    try:
                        usage = monitor.sample()
                        reason = usage_reason(usage)
                        if monitor.final and not reason:
                            reason, result_code, status = "usage_unavailable", 78, "usage_unavailable"
                        if usage is not None and state.get("observation_secret") and not reason:
                            observation.queue_observation(state_path, state, usage=usage)
                    except observation.ObservationError:
                        reason, result_code, status = "usage_unavailable", 78, "usage_unavailable"
                    next_usage = now + args.poll_interval
            if reason:
                stopped = stop_child(process, identity, args.stop_grace)
                finish_local(args, state_path, state, status=status if stopped else "stop_failed", reason=reason,
                             stopped=stopped, exit_code=process.returncode, monitor=monitor, config=config)
                return result_code if stopped else 70
            if inflight is not None:
                try:
                    success, value = inflight["result"].get_nowait()
                except queue.Empty:
                    pass
                else:
                    job, inflight = inflight, None
                    if success and job["kind"] == "control":
                        last_success = time.monotonic()
                        current = value
                        shorten_deadline(current, job["started"])
                        save_supervisor_state(state_path, state, last_project_check_at=utc_now(),
                            observed_revision=current["revision"], observed_run_status=current["status"])
                        if current["stop"]:
                            stopped = stop_child(process, identity, args.stop_grace)
                            finish_local(args, state_path, state, status="stopped_by_project" if stopped else "stop_failed",
                                         reason=current["reason"], stopped=stopped, exit_code=process.returncode, monitor=monitor, config=config)
                            return 75 if stopped else 70
                    elif success:
                        observation.accept_observation(state_path, state, job["payload"], value)
                    else:
                        save_supervisor_state(state_path, state, last_control_error=type(value).__name__)
                    if job["kind"] == "control":
                        next_control = time.monotonic() + args.poll_interval
            if inflight is None:
                started = time.monotonic()
                remaining = args.control_timeout - (started - last_success)
                if deadline is not None:
                    remaining = min(remaining, deadline - started)
                timeout = max(0.001, min(5.0, remaining))
                if started >= next_control:
                    inflight = {"kind": "control", "started": started,
                        "result": start_request(lambda: inspect_project_run(config, args.task_id, args.run_id, timeout=timeout))}
                elif state.get("observation_outbox"):
                    payload = copy.deepcopy(state["observation_outbox"][0])
                    snapshot = copy.deepcopy(state)
                    inflight = {"kind": "observation", "started": started, "payload": payload,
                        "result": start_request(lambda: observation_request(config, snapshot, payload, timeout))}
            interval = min(0.05, args.poll_interval, max(0.0, args.control_timeout - (time.monotonic() - last_success)))
            if deadline is not None:
                interval = min(interval, max(0.0, deadline - time.monotonic()))
            time.sleep(interval)
    except BaseException:
        if process is not None:
            try:
                if identity is not None:
                    stopped = stop_child(process, identity, args.stop_grace)
                else:
                    stopped = terminate_session(process.pid, grace_seconds=args.stop_grace)
                    process.wait(timeout=max(1.0, args.stop_grace))
                finish_local(args, state_path, state, status="interrupted" if stopped else "stop_failed",
                             reason="supervisor_exception", stopped=stopped, exit_code=process.returncode)
            except BaseException:
                pass
        raise
    finally:
        for signum, previous_handler in previous_handlers.items():
            signal.signal(signum, previous_handler)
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
    parser.add_argument("--usage-file", type=Path, help="宿主写入的本次运行私有累计用量 JSON")
    parser.add_argument("--usage-timeout", type=float, default=30.0, help="累计用量文件最长未更新时间，默认 30 秒")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="-- 后面的本机前台命令及参数")
    args = parser.parse_args()
    if args.task_id <= 0 or args.run_id <= 0:
        parser.error("task-id 和 run-id 必须为正整数")
    if (any(not math.isfinite(value) for value in (args.poll_interval, args.control_timeout, args.stop_grace, args.usage_timeout))
            or args.poll_interval < 0.1 or args.control_timeout < args.poll_interval or args.stop_grace < 0.1
            or args.usage_timeout < args.poll_interval):
        parser.error("轮询间隔至少 0.1 秒，控制超时需不少于轮询间隔，停止宽限期至少 0.1 秒")
    return args


def main() -> int:
    args = build_parser()
    try:
        return run_supervisor(args)
    except (SupervisorError, project_api.ProjectApiError, observation.ObservationError, OSError, subprocess.SubprocessError) as exc:
        try:
            state = project_api.read_execution_state(project_api.execution_state_path(args.run_id, args.state))
        except (project_api.ProjectApiError, OSError):
            state = {}
        print(f"Project execution supervisor {observation.redact(exc, state)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
