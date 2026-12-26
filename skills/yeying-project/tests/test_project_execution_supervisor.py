import argparse
import datetime as dt
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import project_api  # noqa: E402
import project_execution_supervisor as supervisor  # noqa: E402


class ProjectExecutionSupervisorTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.state_path = self.root / ".project" / "run-34.json"
        self.state_path.parent.mkdir(mode=0o700)
        project_api.write_execution_state(self.state_path, {
            "task_id": 12,
            "run_id": 34,
            "run_secret": "local-only-run-secret",
            "claim_request_id": "claim-34",
        })
        self.config = {"url": "http://127.0.0.1:1", "agent_access_key": "ak", "agent_secret_key": "sk"}
        self.children = []

    def tearDown(self):
        for child in self.children:
            if child.poll() is None:
                try:
                    supervisor.terminate_session(child.pid, grace_seconds=0.1)
                except (ProcessLookupError, supervisor.SupervisorError):
                    pass
                child.wait(timeout=3)
        self.temp_dir.cleanup()

    def args(self, command, **overrides):
        values = {
            "config": None,
            "task_id": 12,
            "run_id": 34,
            "state": self.state_path,
            "poll_interval": 0.05,
            "control_timeout": 0.3,
            "stop_grace": 0.15,
            "command": command,
        }
        values.update(overrides)
        return argparse.Namespace(**values)

    @staticmethod
    def execution(*, paused=False, revision=3, status="running", run_revision=3):
        return {
            "automation": {"paused": paused, "revision": revision},
            "runs": [{"id": 34, "status": status, "task_revision": run_revision}],
        }

    def run_with_api(self, response, command, **overrides):
        with mock.patch.object(supervisor.project_api, "load_config", return_value=self.config), \
                mock.patch.object(supervisor.project_api, "request_api", side_effect=response):
            return supervisor.run_supervisor(self.args(command, **overrides))

    def test_project_pause_stops_owned_process_group_and_records_reason(self):
        ready = self.root / "ready.json"
        child_code = (
            "import json,os,subprocess,sys,time; "
            "p=subprocess.Popen([sys.executable,'-c',"
            "'import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)']); "
            f"open({str(ready)!r},'w').write(json.dumps({{'parent':os.getpid(),'child':p.pid}})); "
            "time.sleep(60)"
        )
        calls = 0

        def project_response(*_args, **_kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                return self.execution()
            deadline = time.monotonic() + 3
            while not ready.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(ready.exists(), "child process should start before pause is observed")
            return self.execution(paused=True, revision=4)

        result = self.run_with_api(
            project_response,
            [sys.executable, "-c", child_code],
            stop_grace=0.15,
        )

        self.assertEqual(result, 75)
        identity = json.loads(ready.read_text(encoding="utf-8"))
        self.assertGreater(identity["child"], 1)
        deadline = time.monotonic() + 3
        while supervisor.session_members(identity["parent"]) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(supervisor.session_members(identity["parent"]), [])
        saved = project_api.read_execution_state(self.state_path)
        self.assertEqual(saved["supervisor"]["status"], "stopped_by_project")
        self.assertEqual(saved["supervisor"]["stop_reason"], "project_paused")
        self.assertIsNone(saved["run_secret"])

    def test_revision_change_and_terminal_run_stop_the_process(self):
        scenarios = [
            (self.execution(revision=4, run_revision=3), "task_revision_changed"),
            (self.execution(status="cancelled"), "run_cancelled"),
        ]
        for result, reason in scenarios:
            with self.subTest(reason=reason):
                project_api.write_execution_state(self.state_path, {"task_id": 12, "run_id": 34, "run_secret": "test-run-key"})
                ready = self.root / f"{reason}.ready"
                code = f"open({str(ready)!r},'w').write('ready'); import time; time.sleep(60)"
                calls = 0

                def project_response(*_args, **_kwargs):
                    nonlocal calls
                    calls += 1
                    if calls == 1:
                        return self.execution()
                    deadline = time.monotonic() + 2
                    while not ready.exists() and time.monotonic() < deadline:
                        time.sleep(0.01)
                    return result

                self.assertEqual(self.run_with_api(project_response, [sys.executable, "-c", code]), 75)
                saved = project_api.read_execution_state(self.state_path)
                self.assertEqual(saved["supervisor"]["stop_reason"], reason)

    def test_control_plane_outage_stops_after_bounded_timeout(self):
        ready = self.root / "outage.ready"
        code = f"open({str(ready)!r},'w').write('ready'); import time; time.sleep(60)"
        calls = 0

        def project_response(*_args, **_kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                return self.execution()
            raise project_api.ProjectApiError("simulated Project outage")

        result = self.run_with_api(project_response, [sys.executable, "-c", code], control_timeout=0.2)
        self.assertEqual(result, 78)
        saved = project_api.read_execution_state(self.state_path)
        self.assertEqual(saved["supervisor"]["status"], "control_unavailable")
        self.assertEqual(saved["supervisor"]["stop_reason"], "project_control_unavailable")
        self.assertEqual(saved["supervisor"]["last_control_error"], "ProjectApiError")

    def test_normal_child_exit_is_preserved_without_signalling_caller_group(self):
        caller_pid = os.getpid()
        result = self.run_with_api(
            lambda *_args, **_kwargs: self.execution(),
            [sys.executable, "-c", "raise SystemExit(7)"],
        )
        self.assertEqual(result, 7)
        self.assertIsNone(os.kill(caller_pid, 0))
        saved = project_api.read_execution_state(self.state_path)
        self.assertEqual(saved["supervisor"]["status"], "completed")
        self.assertEqual(saved["supervisor"]["exit_code"], 7)

    def test_restart_stops_previous_owned_session_and_never_relaunches_command(self):
        ready = self.root / "orphan.ready"
        sentinel = self.root / "must-not-run"
        code = (
            "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            f"open({str(ready)!r},'w').write('ready'); time.sleep(60)"
        )
        child = subprocess.Popen([sys.executable, "-c", code], start_new_session=True)
        self.children.append(child)
        deadline = time.monotonic() + 2
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        identity = supervisor.process_identity(child.pid)
        self.assertIsNotNone(identity)
        state = project_api.read_execution_state(self.state_path)
        state["supervisor"] = {**identity, "status": "running", "supervisor_id": "previous"}
        project_api.write_execution_state(self.state_path, state)

        def unexpected_project_read(*_args, **_kwargs):
            raise AssertionError("restart recovery must stop an owned process before contacting Project")

        result = self.run_with_api(
            unexpected_project_read,
            [sys.executable, "-c", f"open({str(sentinel)!r},'w').write('unexpected')"],
        )

        self.assertEqual(result, 75)
        child.wait(timeout=3)
        self.assertFalse(sentinel.exists())
        saved = project_api.read_execution_state(self.state_path)
        self.assertEqual(saved["supervisor"]["status"], "recovered_stopped")
        self.assertFalse(supervisor.session_members(child.pid))

    def test_launch_intent_write_failure_prevents_process_start(self):
        ready = self.root / "registration.ready"
        code = f"import os,time; open({str(ready)!r},'w').write(str(os.getpid())); time.sleep(60)"
        with mock.patch.object(supervisor.project_api, "load_config", return_value=self.config), \
                mock.patch.object(supervisor.project_api, "request_api", side_effect=[self.execution()]), \
                mock.patch.object(supervisor.project_api, "write_execution_state", side_effect=OSError("read-only")):
            with self.assertRaisesRegex(OSError, "read-only"):
                supervisor.run_supervisor(self.args([sys.executable, "-c", code]))

        self.assertFalse(ready.exists())

    def test_registration_failure_stops_started_process(self):
        ready = self.root / "registration-started.ready"
        code = f"import os,time; open({str(ready)!r},'w').write(str(os.getpid())); time.sleep(60)"
        original = project_api.write_execution_state
        calls = 0

        def write(path, value):
            nonlocal calls
            calls += 1
            if calls == 2:
                deadline = time.monotonic() + 2
                while not ready.exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                raise OSError("registration disk error")
            return original(path, value)

        with mock.patch.object(supervisor.project_api, "load_config", return_value=self.config), \
                mock.patch.object(supervisor.project_api, "request_api", side_effect=[self.execution()]), \
                mock.patch.object(supervisor.project_api, "write_execution_state", side_effect=write):
            with self.assertRaisesRegex(OSError, "registration disk error"):
                supervisor.run_supervisor(self.args([sys.executable, "-c", code]))
        self.assertTrue(ready.exists())
        with self.assertRaises(ProcessLookupError):
            os.kill(int(ready.read_text()), 0)

    def test_signal_during_process_registration_stops_the_owned_session(self):
        captured = []
        original = supervisor.process_identity
        previous = signal.getsignal(signal.SIGTERM)

        def register(pid):
            identity = original(pid)
            if not captured:
                captured.append(pid)
                handler = signal.getsignal(signal.SIGTERM)
                self.assertTrue(callable(handler), "SIGTERM must be handled before child registration")
                os.kill(os.getpid(), signal.SIGTERM)
            return identity

        with mock.patch.object(supervisor, "process_identity", side_effect=register):
            result = self.run_with_api(lambda *_a, **_k: self.execution(),
                [sys.executable, "-c", "import time; time.sleep(60)"])

        self.assertEqual(result, 128 + signal.SIGTERM)
        self.assertFalse(supervisor.session_members(captured[0]))
        self.assertEqual(signal.getsignal(signal.SIGTERM), previous)
        saved = project_api.read_execution_state(self.state_path)
        self.assertEqual(saved["supervisor"]["stop_reason"], "local_signal")
        self.assertIsNone(saved["run_secret"])

    def protocol_state(self):
        state = project_api.read_execution_state(self.state_path)
        state["observation_secret"] = "local-observation-secret"
        state["observation_sequence"] = 0
        state["control"] = {"version": 1, "deadline": True, "stop_receipts": True, "usage_metrics": ["total_tokens"]}
        project_api.write_execution_state(self.state_path, state)

    def budget_execution(self, *, seconds=10, tokens=None, runtime=False):
        result = self.execution()
        now = dt.datetime.now(dt.timezone.utc)
        result["server_time"] = now.isoformat()
        result["runs"][0]["expires_at"] = (now + dt.timedelta(seconds=seconds)).isoformat()
        result["runs"][0]["capabilities"] = {"budget": {
            "enabled": True, "deadline_source": "task_runtime" if runtime else "run_ttl",
            "limits": {"max_total_tokens": tokens, "max_cost_microusd": None},
            "run_limits": {"runtime_seconds": seconds if runtime else None, "total_tokens": tokens, "cost_microusd": None},
        }}
        return result

    def test_deadline_stops_the_process_while_a_network_request_is_still_blocked(self):
        self.protocol_state()
        ready = self.root / "deadline.ready"
        code = f"import os,time; open({str(ready)!r},'w').write(str(os.getpid())); time.sleep(60)"
        reads = 0
        receipts = []

        def response(_config, _method, path, payload, **_kwargs):
            nonlocal reads
            if path.endswith("/observe"):
                self.assertTrue(ready.exists())
                self.assertFalse(supervisor.session_members(int(ready.read_text())))
                receipts.append(payload["observation"])
                return {"id": 34, "observation_sequence": payload["observation"]["sequence"]}
            reads += 1
            if reads > 1:
                time.sleep(2)
            return self.budget_execution(seconds=0.4, runtime=True)

        started = time.monotonic()
        result = self.run_with_api(response, [sys.executable, "-c", code], control_timeout=3)
        self.assertEqual(result, 75)
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertEqual(receipts[-1]["stop"]["reason"], "budget_runtime")
        self.assertTrue(receipts[-1]["stop"]["process_group_exited"])
        self.assertEqual(receipts[-1]["stop"]["host_interrupt"], "unavailable")

    def test_control_refresh_cannot_extend_a_fixed_monotonic_deadline(self):
        self.protocol_state()
        receipts = []

        def response(_config, _method, path, payload, **_kwargs):
            if path.endswith("/observe"):
                receipts.append(payload["observation"])
                return {"id": 34, "observation_sequence": payload["observation"]["sequence"]}
            return self.budget_execution(seconds=0.35, runtime=True)

        started = time.monotonic()
        result = self.run_with_api(response, [sys.executable, "-c", "import time; time.sleep(60)"])
        self.assertEqual(result, 75)
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertEqual(receipts[-1]["stop"]["reason"], "budget_runtime")

    def test_token_limit_stops_before_uploading_the_final_receipt(self):
        self.protocol_state()
        usage_path = self.root / "usage.json"
        usage_path.write_text(json.dumps({"task_id": 12, "run_id": 34,
            "usage": {"total_tokens": 0, "cost_microusd": None}}))
        usage_path.chmod(0o600)
        ready = self.root / "tokens.ready"
        final = {"task_id": 12, "run_id": 34, "usage": {"total_tokens": 10, "cost_microusd": None}, "final": True}
        code = (f"import os,time; open({str(ready)!r},'w').write(str(os.getpid())); "
                f"open({str(usage_path)!r},'w').write({json.dumps(final)!r}); time.sleep(60)")
        receipts = []

        def response(_config, _method, path, payload, **_kwargs):
            if path.endswith("/observe"):
                if "stop" in payload["observation"]:
                    self.assertFalse(supervisor.session_members(int(ready.read_text())))
                receipts.append(payload["observation"])
                return {"id": 34, "observation_sequence": payload["observation"]["sequence"]}
            return self.budget_execution(tokens=10)

        self.assertEqual(self.run_with_api(response, [sys.executable, "-c", code], usage_file=usage_path), 75)
        self.assertEqual(receipts[-1]["usage"]["total_tokens"], 10)
        self.assertTrue(receipts[-1]["usage_final"])
        self.assertEqual(receipts[-1]["stop"]["reason"], "budget_tokens")

    def test_missing_required_usage_prevents_launch_and_stale_usage_stops_running_command(self):
        self.protocol_state()
        sentinel = self.root / "must-not-start"
        usage_path = self.root / "usage.json"
        receipts = []

        def response(_config, _method, path, payload, **_kwargs):
            if path.endswith("/observe"):
                receipts.append(payload["observation"])
                return {"id": 34, "observation_sequence": payload["observation"]["sequence"]}
            return self.budget_execution(tokens=10)

        result = self.run_with_api(response, [sys.executable, "-c", f"open({str(sentinel)!r},'w').write('bad')"])
        self.assertEqual(result, 78)
        self.assertFalse(sentinel.exists())
        self.assertEqual(receipts[-1]["stop"]["reason"], "usage_unavailable")
        project_api.write_execution_state(self.state_path, {"task_id": 12, "run_id": 34, "run_secret": "test-run-key"})
        self.protocol_state()
        usage_path.write_text('{"task_id":12,"run_id":34,"usage":{"total_tokens":0,"cost_microusd":null}}')
        usage_path.chmod(0o600)
        result = self.run_with_api(response, [sys.executable, "-c", "import time; time.sleep(60)"],
                                   usage_file=usage_path, usage_timeout=0.2)
        self.assertEqual(result, 78)
        self.assertEqual(receipts[-1]["stop"]["reason"], "usage_unavailable")
        self.assertNotIn("usage_final", receipts[-1])

    def test_completed_run_is_not_replayed_on_a_second_invocation(self):
        sentinel = self.root / "must-not-replay"
        self.assertEqual(self.run_with_api(lambda *_a, **_k: self.execution(), [sys.executable, "-c", "pass"]), 0)
        self.assertEqual(self.run_with_api(lambda *_a, **_k: self.execution(),
            [sys.executable, "-c", f"open({str(sentinel)!r},'w').write('bad')"]), 75)
        self.assertFalse(sentinel.exists())

    def test_pending_exit_receipt_prevents_launch_before_acknowledgement(self):
        self.protocol_state()
        state = project_api.read_execution_state(self.state_path)
        supervisor.observation.queue_observation(self.state_path, state, stop={
            "reason": "process_completed", "host_interrupt": "unavailable",
            "process_group_exited": True, "exit_code": 0,
        })
        sentinel = self.root / "pending-exit-must-not-replay"
        with self.assertRaisesRegex(supervisor.SupervisorError, "退出回执"):
            self.run_with_api(lambda *_a, **_k: self.execution(),
                [sys.executable, "-c", f"open({str(sentinel)!r},'w').write('bad')"])
        self.assertFalse(sentinel.exists())

    def test_remote_exit_receipt_prevents_launch_after_claim_recovery(self):
        response = self.execution()
        response["runs"][0]["process_exit_reported_at"] = "2026-12-25T00:00:00+00:00"
        sentinel = self.root / "remote-exit-must-not-replay"
        with self.assertRaisesRegex(supervisor.SupervisorError, "退出回执"):
            self.run_with_api(lambda *_a, **_k: response,
                [sys.executable, "-c", f"open({str(sentinel)!r},'w').write('bad')"])
        self.assertFalse(sentinel.exists())

    def test_final_usage_cannot_be_used_as_a_fresh_heartbeat_for_a_running_process(self):
        self.protocol_state()
        usage_path = self.root / "usage.json"
        final = {"task_id": 12, "run_id": 34,
                 "usage": {"total_tokens": 1, "cost_microusd": None}, "final": True}
        usage_path.write_text(json.dumps(final))
        usage_path.chmod(0o600)
        sentinel = self.root / "final-must-not-start"
        receipts = []

        def response(_config, _method, path, payload, **_kwargs):
            if path.endswith("/observe"):
                receipts.append(payload["observation"])
                return {"id": 34, "observation_sequence": payload["observation"]["sequence"]}
            return self.budget_execution(tokens=10)

        self.assertEqual(self.run_with_api(response,
            [sys.executable, "-c", f"open({str(sentinel)!r},'w').write('bad')"], usage_file=usage_path), 78)
        self.assertFalse(sentinel.exists())
        project_api.write_execution_state(self.state_path, {"task_id": 12, "run_id": 34, "run_secret": "test-run-key"})
        self.protocol_state()
        usage_path.write_text(json.dumps({**final, "final": False}))
        code = (f"import time; open({str(sentinel)!r},'w').write('ready'); "
                f"open({str(usage_path)!r},'w').write({json.dumps(final)!r}); time.sleep(60)")
        self.assertEqual(self.run_with_api(response, [sys.executable, "-c", code], usage_file=usage_path), 78)
        self.assertEqual(receipts[-1]["stop"]["reason"], "usage_unavailable")
        self.assertTrue(receipts[-1]["usage_final"])

    def test_child_process_in_another_group_of_the_same_session_is_also_stopped(self):
        ready = self.root / "subgroup.ready"
        code = ("import os,subprocess,sys,time; p=subprocess.Popen([sys.executable,'-c',"
                "'import os,time; os.setpgrp(); time.sleep(60)']); "
                f"open({str(ready)!r},'w').write(str(p.pid)); time.sleep(60)")
        calls = 0

        def response(*_args, **_kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                return self.execution()
            deadline = time.monotonic() + 2
            while not ready.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            time.sleep(0.05)
            return self.execution(paused=True)

        self.assertEqual(self.run_with_api(response, [sys.executable, "-c", code]), 75)
        with self.assertRaises(ProcessLookupError):
            os.kill(int(ready.read_text()), 0)

    def test_fast_exiting_leader_does_not_leave_descendant_running(self):
        ready = self.root / "fast-exit.ready"
        code = (
            "import subprocess,sys; "
            "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); "
            f"open({str(ready)!r},'w').write(str(p.pid))"
        )
        with mock.patch.object(supervisor.project_api, "load_config", return_value=self.config), \
                mock.patch.object(supervisor.project_api, "request_api", side_effect=[self.execution()]), \
                mock.patch.object(supervisor, "process_identity", return_value=None):
            result = supervisor.run_supervisor(self.args([sys.executable, "-c", code]))

        self.assertEqual(result, 0)
        pid = int(ready.read_text(encoding="utf-8"))
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_orphan_identity_mismatch_refuses_to_signal_unrelated_process(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        self.children.append(child)
        identity = supervisor.process_identity(child.pid)
        self.assertIsNotNone(identity)
        identity["start_token"] = "different-process"
        with self.assertRaises(supervisor.SupervisorError):
            supervisor.terminate_session(child.pid, grace_seconds=0.1, saved_identity=identity)
        self.assertIsNone(child.poll())

    def test_second_supervisor_cannot_acquire_same_run_lock(self):
        descriptor = supervisor.acquire_lock(self.state_path)
        try:
            with self.assertRaises(supervisor.SupervisorError):
                supervisor.acquire_lock(self.state_path)
        finally:
            os.close(descriptor)

    def test_parser_requires_explicit_command_separator(self):
        with mock.patch.object(sys, "argv", [
            "project_execution_supervisor.py", "--task-id", "12", "--run-id", "34",
            "--", "echo", "ready",
        ]):
            args = supervisor.build_parser()
        self.assertEqual(args.command, ["--", "echo", "ready"])


if __name__ == "__main__":
    unittest.main()
