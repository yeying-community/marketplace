import argparse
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
        self.assertEqual(saved["run_secret"], "local-only-run-secret")

    def test_revision_change_and_terminal_run_stop_the_process(self):
        scenarios = [
            (self.execution(revision=4, run_revision=3), "task_revision_changed"),
            (self.execution(status="cancelled"), "run_cancelled"),
        ]
        for result, reason in scenarios:
            with self.subTest(reason=reason):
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

    def test_registration_failure_stops_started_process(self):
        ready = self.root / "registration.ready"
        code = f"import os,time; open({str(ready)!r},'w').write(str(os.getpid())); time.sleep(60)"
        with mock.patch.object(supervisor.project_api, "load_config", return_value=self.config), \
                mock.patch.object(supervisor.project_api, "request_api", side_effect=[self.execution()]), \
                mock.patch.object(supervisor.project_api, "write_execution_state", side_effect=OSError("read-only")):
            with self.assertRaisesRegex(OSError, "read-only"):
                supervisor.run_supervisor(self.args([sys.executable, "-c", code]))

        self.assertTrue(ready.exists())
        pid = int(ready.read_text(encoding="utf-8"))
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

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
