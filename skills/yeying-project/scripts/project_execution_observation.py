#!/usr/bin/env python3
"""Private cumulative usage and a bounded, durable Project observation outbox."""

from __future__ import annotations

import copy
import json
import os
import stat
import time
from pathlib import Path
from typing import Any

METRICS = ("total_tokens", "cost_microusd")
MAX_COUNTER = 1_000_000_000_000
STOP_REASONS = {
    "process_completed", "project_paused", "task_revision_changed", "run_cancelled", "run_expired",
    "run_state_changed", "budget_runtime", "budget_tokens", "budget_cost", "local_signal",
    "project_control_unavailable", "supervisor_restarted", "supervisor_exception", "usage_unavailable",
}


class ObservationError(RuntimeError):
    pass


def redact(value: Any, state: dict[str, Any]) -> str:
    message = str(value)
    for field in ("run_secret", "observation_secret"):
        secret = state.get(field)
        if isinstance(secret, str) and secret:
            message = message.replace(secret, "[redacted]")
    return message


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ObservationError("私有 JSON 文件包含重复字段")
        result[key] = value
    return result


def read_private_json(path: Path) -> tuple[dict[str, Any], os.stat_result]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        if path.is_symlink():
            raise ObservationError("私有 JSON 文件不能是符号链接")
        descriptor = os.open(path, flags)
        with os.fdopen(descriptor, "rb") as stream:
            metadata = os.fstat(stream.fileno())
            if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid()
                    or stat.S_IMODE(metadata.st_mode) & 0o077 or metadata.st_size > 65_536):
                raise ObservationError("私有 JSON 文件必须属于当前用户、为普通文件、仅本人可读且不超过 64 KiB")
            raw = stream.read(65_537)
            if len(raw) > 65_536:
                raise ObservationError("私有 JSON 文件超过 64 KiB")
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except ObservationError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ObservationError("无法读取有效的私有 JSON 文件") from exc
    if not isinstance(data, dict):
        raise ObservationError("私有 JSON 文件必须是对象")
    return data, metadata


def validate_usage(usage: Any, previous: dict[str, Any] | None = None) -> dict[str, int | None]:
    if not isinstance(usage, dict) or not usage or set(usage) - set(METRICS):
        raise ObservationError("累计用量只允许 total_tokens 和 cost_microusd")
    result = {}
    for metric in METRICS:
        if metric not in usage:
            continue
        value = usage[metric]
        if value is not None and (type(value) is not int or not 0 <= value <= MAX_COUNTER):
            raise ObservationError("累计用量必须为范围内的非负整数或空值")
        prior = (previous or {}).get(metric)
        if prior is not None and (value is None or value < prior):
            raise ObservationError("累计用量不能减少或由已知改为未知")
        result[metric] = value
    return result


def validate_stop(stop: Any) -> dict[str, Any]:
    if (not isinstance(stop, dict) or set(stop) - {"reason", "host_interrupt", "process_group_exited", "exit_code"}
            or not isinstance(stop.get("reason"), str) or stop["reason"] not in STOP_REASONS
            or not isinstance(stop.get("host_interrupt"), str)
            or stop["host_interrupt"] not in {"not_requested", "requested", "confirmed", "unavailable"}
            or "process_group_exited" not in stop
            or (stop["process_group_exited"] is not None and type(stop["process_group_exited"]) is not bool)
            or (stop.get("exit_code") is not None
                and (type(stop["exit_code"]) is not int or not -255 <= stop["exit_code"] <= 255))):
        raise ObservationError("本机停止回执格式无效")
    return {key: stop.get(key) for key in ("reason", "host_interrupt", "process_group_exited", "exit_code")}


class UsageMonitor:
    """Track file freshness with monotonic time after the first filesystem sample."""

    def __init__(self, path: Path | None, task_id: int, run_id: int, *, timeout: float,
                 required: tuple[str, ...] = (), previous: dict[str, Any] | None = None):
        self.path, self.task_id, self.run_id = path, task_id, run_id
        self.timeout, self.required = timeout, required
        self.previous = previous or {}
        self.final = False
        self._mtime_ns = None
        self._updated_at = None

    def sample(self) -> dict[str, int | None] | None:
        if self.path is None:
            if self.required:
                raise ObservationError("当前预算要求绑定本次运行的私有累计用量文件")
            return None
        data, metadata = read_private_json(self.path)
        if (set(data) - {"task_id", "run_id", "usage", "final"}
                or type(data.get("task_id")) is not int or data["task_id"] != self.task_id
                or type(data.get("run_id")) is not int or data["run_id"] != self.run_id
                or type(data.get("final", False)) is not bool):
            raise ObservationError("累计用量文件与任务、运行不匹配或包含无效字段")
        usage = validate_usage(data.get("usage"), self.previous)
        if any(metric not in usage or usage[metric] is None for metric in self.required):
            raise ObservationError("累计用量文件缺少预算要求的已知用量")
        if any(metric in self.previous and metric not in usage for metric in METRICS):
            raise ObservationError("累计用量文件不能删除已报告的指标")
        final = data.get("final", False)
        if self.final and (not final or usage != self.previous):
            raise ObservationError("已声明最终的累计用量不能继续变更")
        now = time.monotonic()
        if self._mtime_ns != metadata.st_mtime_ns:
            age = time.time() - metadata.st_mtime
            if age < -1:
                raise ObservationError("累计用量文件修改时间超前，无法确认新鲜度")
            self._updated_at = now - max(0.0, age)
            self._mtime_ns = metadata.st_mtime_ns
        if not final and self._updated_at is not None and now - self._updated_at >= self.timeout:
            raise ObservationError("累计用量文件长时间未更新，停止受监督命令")
        self.previous, self.final = usage, final
        return dict(usage)


def queue_observation(state_path: Path, state: dict[str, Any], *, usage=None, stop=None,
                      usage_final: bool = False) -> bool:
    """Keep the first uncertain request immutable and coalesce at most one successor."""
    import project_api

    if not state.get("observation_secret"):
        raise ObservationError("运行状态缺少观察凭据，不能上传用量或停止回执")
    if usage is None and stop is None:
        raise ObservationError("观察需要累计用量或本机停止回执")
    before = copy.deepcopy(state)
    latest = dict(state.get("observation_local_usage") or {})
    if usage is not None:
        latest.update(validate_usage(usage, latest))
    normalized_stop = validate_stop(stop) if stop is not None else None
    if usage_final and (usage is None or not all(metric in usage for metric in METRICS)):
        raise ObservationError("最终用量需显式包含两项指标，未知指标使用空值")
    outbox = state.get("observation_outbox") or []
    if not isinstance(outbox, list) or len(outbox) > 2:
        raise ObservationError("本地观察待发送队列格式无效")
    payload = {}
    if latest:
        payload["usage"] = latest
    if normalized_stop is not None:
        payload["stop"] = normalized_stop
    if usage_final:
        payload["usage_final"] = True
    prior = outbox[-1] if outbox else state.get("observation_last_payload", {})
    if usage_final and not (state.get("observation_process_exited")
            or (normalized_stop or {}).get("process_group_exited") is True
            or prior.get("stop", {}).get("process_group_exited") is True):
        raise ObservationError("最终用量需要先确认本机进程已退出或同时提供退出回执")
    if {key: value for key, value in prior.items() if key != "sequence"} == payload:
        return False
    if prior.get("usage_final"):
        raise ObservationError("最终用量已进入发送队列，不能继续修改")
    if prior.get("stop", {}).get("process_group_exited") is True:
        if not usage_final or (normalized_stop is not None and normalized_stop != prior["stop"]):
            raise ObservationError("停止回执已固定，仅允许补交最终累计用量")
        payload["stop"] = prior["stop"]
    if len(outbox) == 2:
        # The unsent successor can be replaced. The first request's outcome is
        # uncertain and its sequence and exact payload must remain unchanged.
        payload["sequence"] = outbox[1]["sequence"]
        outbox[1] = payload
    else:
        sequence = outbox[-1]["sequence"] if outbox else state.get("observation_sequence", 0)
        if type(sequence) is not int or not 0 <= sequence < 4_294_967_295:
            raise ObservationError("本地观察序号格式无效或已耗尽")
        payload["sequence"] = sequence + 1
        outbox.append(payload)
    state["observation_outbox"] = outbox
    state["observation_local_usage"] = latest
    try:
        project_api.write_execution_state(state_path, state)
    except BaseException:
        state.clear()
        state.update(before)
        raise
    return True


def flush_observations(config: dict[str, str], state_path: Path, state: dict[str, Any], *, timeout: float = 5) -> list[dict[str, Any]]:
    import project_api

    secret = state.get("observation_secret")
    if not isinstance(secret, str) or not secret:
        raise ObservationError("运行状态缺少观察凭据")
    deadline = time.monotonic() + max(0.0, timeout)
    results = []
    while state.get("observation_outbox"):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ObservationError("观察上传超过本次时限，待发送内容已保留")
        payload = copy.deepcopy(state["observation_outbox"][0])
        try:
            result = project_api.request_api(config, "POST", "/api/project/execution/observe", {
                "task_id": state["task_id"], "run_id": state["run_id"], "observation": payload,
            }, profile="agent", extra_headers={"X-YY-Observation-Secret": secret}, timeout=remaining)
        except project_api.ProjectApiError as exc:
            raise ObservationError(redact(exc, state)) from None
        accept_observation(state_path, state, payload, result)
        results.append(result)
    return results


def accept_observation(state_path: Path, state: dict[str, Any], payload: dict[str, Any], result: Any) -> None:
    import project_api

    if (not isinstance(result, dict) or type(result.get("id")) is not int or result["id"] != state["run_id"]
            or type(result.get("observation_sequence")) is not int
            or result["observation_sequence"] != payload["sequence"]
            or not state.get("observation_outbox") or state["observation_outbox"][0] != payload):
        raise ObservationError("Project 观察响应与当前运行、序号或待发送内容不匹配，待发送内容已保留")
    before = copy.deepcopy(state)
    state["observation_sequence"] = payload["sequence"]
    state["observation_last_payload"] = payload
    state["observation_outbox"].pop(0)
    if payload.get("stop", {}).get("process_group_exited") is True:
        state["observation_process_exited"] = True
    try:
        project_api.write_execution_state(state_path, state)
    except BaseException:
        state.clear()
        state.update(before)
        raise
