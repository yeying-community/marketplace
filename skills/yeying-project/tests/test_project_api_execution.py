import json
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import project_api  # noqa: E402


class ProjectApiExecutionTest(unittest.TestCase):
    def setUp(self):
        self.config = {
            "url": "https://project.example",
            "access_key": "project-ak",
            "secret_key": "project-sk",
            "agent_access_key": "agent-ak",
            "agent_secret_key": "agent-sk",
        }

    def test_request_api_uses_agent_profile_and_run_secret_header(self):
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return b'{"ret":1,"data":{"ok":true}}'

        with mock.patch.object(project_api.urllib.request, "urlopen", return_value=Response()) as urlopen:
            result = project_api.request_api(
                self.config,
                "POST",
                "/api/project/execution/report",
                {"task_id": 12, "run_id": 34, "status": "running", "summary": "working"},
                profile="agent",
                extra_headers={"X-YY-Run-Secret": "private-run-key"},
            )

        request = urlopen.call_args.args[0]
        self.assertTrue(result["ok"])
        self.assertEqual(request.get_header("X-yy-ak"), "agent-ak")
        self.assertEqual(request.get_header("X-yy-run-secret"), "private-run-key")
        self.assertNotIn("private-run-key", request.data.decode("utf-8"))

    def test_request_api_rejects_invalid_response_envelopes_and_encoding(self):
        for raw in (b'[]', b'null', b'1', b'{"ret":true,"data":{}}', b'\xff', b'{broken'):
            with self.subTest(raw=raw), mock.patch.object(project_api.urllib.request, "urlopen") as opening:
                opening.return_value.__enter__.return_value.read.return_value = raw
                with self.assertRaises(project_api.ProjectApiError):
                    project_api.request_api(self.config, "GET", "/api/project/execution/one", {"task_id": 12})

    def test_claim_response_rejects_cross_run_untyped_credentials_and_invalid_capabilities(self):
        valid = {"run": {"id": 34, "task_id": 12}, "run_secret": "private-run-key"}
        project_api.validate_claim_response(valid, 12, 34)
        invalid = [
            None, [], {**valid, "run": {"id": 35}}, {**valid, "run": {"id": "34"}},
            {**valid, "run": {"id": 34, "task_id": 13}}, {**valid, "run_secret": True},
            {**valid, "run_secret": {"private": "value"}}, {**valid, "observation_secret": []},
            {**valid, "run": {"id": 34, "capabilities": []}},
            {**valid, "run": {"id": 34, "observation_sequence": True}},
            {**valid, "run": {"id": 34, "capabilities": {"budget": {"enabled": True}}}},
        ]
        for response in invalid:
            with self.subTest(response=response), self.assertRaises(project_api.ProjectApiError):
                project_api.validate_claim_response(response, 12, 34)

    def test_execution_state_binding_does_not_coerce_strings_booleans_or_containers(self):
        for task_id, run_id in (("12", 34), (12, "34"), (True, 34), ([], 34), (12, {})):
            with self.subTest(task_id=task_id, run_id=run_id), self.assertRaises(project_api.ProjectApiError):
                project_api.validate_execution_binding({"task_id": task_id, "run_id": run_id}, 12, 34)

    def test_execution_one_loads_task_context_and_bound_discussion(self):
        calls = []

        def request(_config, method, path, params, **kwargs):
            calls.append((method, path, params, kwargs))
            if path == "/api/project/task/one":
                return {"id": 12, "dialog_id": 56}
            if path == "/api/dialog/msg/list":
                return [{"id": 78, "text": "discussion"}]
            return {"path": path}

        with mock.patch.object(sys, "argv", ["project_api.py", "execution-one", "--task-id", "12"]), \
                mock.patch.object(project_api, "load_config", return_value=self.config), \
                mock.patch.object(project_api, "request_api", side_effect=request), \
                mock.patch("builtins.print"):
            self.assertEqual(project_api.main(), 0)

        self.assertEqual([call[1] for call in calls], [
            "/api/project/task/one", "/api/project/task/content", "/api/project/task/flow",
            "/api/project/task/files", "/api/project/execution/one", "/api/dialog/msg/list",
        ])
        self.assertEqual(calls[-1][2], {"dialog_id": 56, "task_id": 12, "take": 50})
        self.assertTrue(all(call[3]["profile"] == "agent" for call in calls))

    def test_execution_claim_saves_secret_without_printing_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "run.json"
            calls = []

            def request(_config, method, path, params, **kwargs):
                calls.append((method, path, params, kwargs))
                return {"run": {"id": 34, "status": "running"}, "run_secret": "private-run-key"}

            output = []
            with mock.patch.object(sys, "argv", [
                "project_api.py", "execution-claim", "--task-id", "12", "--run-id", "34",
                "--state", str(state_path), "--source-tool", "codex", "--model", "gpt-test",
                "--session-id", "thread-1",
            ]), mock.patch.object(project_api, "load_config", return_value=self.config), \
                    mock.patch.object(project_api, "request_api", side_effect=request), \
                    mock.patch("builtins.print", side_effect=lambda value: output.append(value)):
                self.assertEqual(project_api.main(), 0)

            saved = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["run_secret"], "private-run-key")
            self.assertTrue(saved["claim_request_id"])
            self.assertEqual(stat.S_IMODE(state_path.stat().st_mode), 0o600)
            self.assertNotIn("private-run-key", "\n".join(output))
            self.assertEqual(calls[0][3]["profile"], "agent")
            self.assertEqual(calls[0][2]["claim_id"], saved["claim_request_id"])
            self.assertEqual(calls[0][2]["identity"]["session_id"], "thread-1")

    def test_execution_claim_does_not_reach_server_if_claim_key_cannot_be_saved(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "run.json"
            with mock.patch.object(sys, "argv", [
                "project_api.py", "execution-claim", "--task-id", "12", "--run-id", "34",
                "--state", str(state_path), "--source-tool", "codex", "--model", "gpt-test",
            ]), mock.patch.object(project_api, "load_config", return_value=self.config), \
                    mock.patch.object(project_api, "write_execution_state", side_effect=OSError("read-only")), \
                    mock.patch.object(project_api, "request_api") as request, \
                    mock.patch("builtins.print"):
                self.assertEqual(project_api.main(), 1)

            request.assert_not_called()
            self.assertFalse(state_path.exists())

    def test_execution_claim_retries_with_persisted_request_id_after_lost_response(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "run.json"
            calls = []
            attempts = 0

            def request(_config, _method, _path, params, **_kwargs):
                nonlocal attempts
                calls.append(params)
                attempts += 1
                if attempts == 1:
                    raise project_api.ProjectApiError("simulated response loss")
                return {"run": {"id": 34, "status": "running"}, "run_secret": "recoverable-run-key"}

            for expected_result in (1, 0):
                with mock.patch.object(sys, "argv", [
                    "project_api.py", "execution-claim", "--task-id", "12", "--run-id", "34",
                    "--state", str(state_path), "--source-tool", "codex", "--model", "gpt-test",
                    "--session-id", "thread-1",
                ]), mock.patch.object(project_api, "load_config", return_value=self.config), \
                        mock.patch.object(project_api, "request_api", side_effect=request), \
                        mock.patch("builtins.print"):
                    self.assertEqual(project_api.main(), expected_result)

            self.assertEqual(calls[0]["claim_id"], calls[1]["claim_id"])
            self.assertEqual(calls[0]["identity"], calls[1]["identity"])
            saved = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["run_secret"], "recoverable-run-key")

    def test_execution_request_uses_project_profile_and_server_revision(self):
        calls = []

        def request(_config, method, path, params, **kwargs):
            calls.append((method, path, params, kwargs))
            return {"id": 34, "task_revision": 4}

        with mock.patch.object(sys, "argv", [
            "project_api.py", "execution-request", "--task-id", "12", "--revision", "4",
        ]), mock.patch.object(project_api, "load_config", return_value=self.config), \
                mock.patch.object(project_api, "request_api", side_effect=request), \
                mock.patch("builtins.print"):
            self.assertEqual(project_api.main(), 0)

        self.assertEqual(calls[0][0:3], (
            "POST", "/api/project/execution/request", {"task_id": 12, "revision": 4},
        ))
        self.assertEqual(calls[0][3], {})

    def test_execution_plan_sends_reviewable_proposal_with_project_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            proposal = Path(tmp) / "proposal.json"
            proposal.write_text(json.dumps({"budget": {"max_runs": 2}, "reason": "限制本轮尝试"}))
            with mock.patch.object(sys, "argv", ["project_api.py", "execution-plan", "--task-id", "12",
                    "--revision", "3", "--proposal-file", str(proposal)]), \
                    mock.patch.object(project_api, "load_config", return_value=self.config), \
                    mock.patch.object(project_api, "request_api", return_value={"revision": 4}) as request, \
                    mock.patch("builtins.print"):
                self.assertEqual(project_api.main(), 0)
            self.assertEqual(request.call_args.args[2], "/api/project/execution/plan")
            self.assertEqual(request.call_args.args[3]["proposal"]["budget"], {"max_runs": 2})
            self.assertEqual(request.call_args.kwargs, {})

    def test_supervised_claim_keeps_control_identity_and_both_secrets_recoverable(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "run.json"
            calls = []

            def request(_config, _method, _path, payload, **_kwargs):
                calls.append(payload)
                if len(calls) == 1:
                    raise project_api.ProjectApiError("lost response")
                return {"run": {"id": 34, "observation_sequence": 0}, "run_secret": "private-run-key",
                        "observation_secret": "private-observation-key", "observation_expires_at": "2027-01-01T00:00:00Z"}

            output = []
            for expected, options in ((1, ["--supervised", "--usage-metric", "total_tokens"]), (0, [])):
                with mock.patch.object(sys, "argv", ["project_api.py", "execution-claim", "--task-id", "12",
                        "--run-id", "34", "--state", str(state_path), "--source-tool", "codex", *options]), \
                        mock.patch.object(project_api, "load_config", return_value=self.config), \
                        mock.patch.object(project_api, "request_api", side_effect=request), \
                        mock.patch("builtins.print", side_effect=lambda value, **_kw: output.append(str(value))):
                    self.assertEqual(project_api.main(), expected)
            self.assertEqual(calls[0], calls[1])
            self.assertEqual(calls[1]["control"], {"version": 1, "deadline": True, "stop_receipts": True, "usage_metrics": ["total_tokens"]})
            saved = project_api.read_execution_state(state_path)
            self.assertEqual(saved["observation_secret"], "private-observation-key")
            self.assertNotIn("private-observation-key", "\n".join(output))
            self.assertNotIn("private-run-key", "\n".join(output))

    def test_claim_control_can_be_corrected_only_after_a_definite_rejection(self):
        for rejected in (True, False):
            with self.subTest(server_rejected=rejected), tempfile.TemporaryDirectory() as tmp:
                state_path = Path(tmp) / "run.json"
                calls = []

                def request(_config, _method, _path, payload, **_kwargs):
                    calls.append(payload)
                    if len(calls) == 1:
                        raise project_api.ProjectApiError("missing control" if rejected else "response lost",
                            server_rejected=rejected)
                    return {"run": {"id": 34}, "run_secret": "private-run-key",
                            "observation_secret": "private-observation-key"}

                for index, options in enumerate(([], ["--supervised", "--usage-metric", "total_tokens"])):
                    with mock.patch.object(sys, "argv", ["project_api.py", "execution-claim", "--task-id", "12",
                            "--run-id", "34", "--state", str(state_path), "--source-tool", "codex", *options]), \
                            mock.patch.object(project_api, "load_config", return_value=self.config), \
                            mock.patch.object(project_api, "request_api", side_effect=request), \
                            mock.patch("builtins.print"):
                        self.assertEqual(project_api.main(), 0 if rejected and index == 1 else 1)
                saved = project_api.read_execution_state(state_path)
                if rejected:
                    self.assertEqual(len(calls), 2)
                    self.assertEqual(calls[0]["claim_id"], calls[1]["claim_id"])
                    self.assertEqual(calls[0]["identity"], calls[1]["identity"])
                    self.assertEqual(calls[1]["control"]["usage_metrics"], ["total_tokens"])
                    self.assertNotIn("claim_rejected", saved)
                else:
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(saved["control"], {})
                    self.assertNotIn("run_secret", saved)

    def test_corrected_claim_preserves_capabilities_after_an_uncertain_response(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "run.json"
            calls = []

            def request(_config, _method, _path, payload, **_kwargs):
                calls.append(payload)
                if len(calls) == 1:
                    raise project_api.ProjectApiError("control required", server_rejected=True)
                if len(calls) == 2:
                    saved = project_api.read_execution_state(state_path)
                    self.assertNotIn("claim_rejected", saved)
                    self.assertEqual(saved["control"], payload["control"])
                    raise project_api.ProjectApiError("response lost")
                return {"run": {"id": 34}, "run_secret": "recovered-key"}

            attempts = (([], 1), (["--supervised", "--usage-metric", "total_tokens"], 1),
                (["--supervised", "--usage-metric", "cost_microusd"], 1), ([], 0))
            for options, expected in attempts:
                with mock.patch.object(sys, "argv", ["project_api.py", "execution-claim", "--task-id", "12",
                        "--run-id", "34", "--state", str(state_path), "--source-tool", "codex", *options]), \
                        mock.patch.object(project_api, "load_config", return_value=self.config), \
                        mock.patch.object(project_api, "request_api", side_effect=request), \
                        mock.patch("builtins.print"):
                    self.assertEqual(project_api.main(), expected)
            self.assertEqual(len(calls), 3)
            self.assertEqual(calls[1], calls[2])
            self.assertEqual(calls[2]["claim_id"], calls[0]["claim_id"])

    def test_observation_upload_survives_cleared_execution_secret(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path, usage, stop = (Path(tmp) / name for name in ("run.json", "usage.json", "stop.json"))
            project_api.write_execution_state(state_path, {"task_id": 12, "run_id": 34, "run_secret": None,
                "observation_secret": "private-observation-key", "observation_sequence": 0})
            usage.write_text('{"task_id":12,"run_id":34,"usage":{"total_tokens":15,"cost_microusd":null},"final":true}')
            stop.write_text('{"reason":"project_paused","host_interrupt":"unavailable","process_group_exited":true,"exit_code":-15}')
            usage.chmod(0o600)
            stop.chmod(0o600)
            with mock.patch.object(sys, "argv", ["project_api.py", "execution-observe", "--task-id", "12",
                    "--run-id", "34", "--state", str(state_path), "--usage-file", str(usage), "--stop-file", str(stop)]), \
                    mock.patch.object(project_api, "load_config", return_value=self.config), \
                    mock.patch.object(project_api, "request_api", return_value={"id": 34, "observation_sequence": 1}) as request, \
                    mock.patch("builtins.print"):
                self.assertEqual(project_api.main(), 0)
            self.assertEqual(request.call_args.args[2], "/api/project/execution/observe")
            self.assertTrue(request.call_args.args[3]["observation"]["usage_final"])
            self.assertEqual(request.call_args.kwargs["extra_headers"], {"X-YY-Observation-Secret": "private-observation-key"})
            saved = project_api.read_execution_state(state_path)
            self.assertEqual(saved["observation_sequence"], 1)
            self.assertEqual(saved["observation_outbox"], [])

    def test_cli_observation_retries_only_the_persisted_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "run.json"
            payload = {"sequence": 1, "usage": {"total_tokens": 5}}
            project_api.write_execution_state(state_path, {"task_id": 12, "run_id": 34,
                "observation_secret": "private-observation-key", "observation_outbox": [payload]})
            with mock.patch.object(sys, "argv", ["project_api.py", "execution-observe", "--task-id", "12",
                    "--run-id", "34", "--state", str(state_path), "--retry"]), \
                    mock.patch.object(project_api, "load_config", return_value=self.config), \
                    mock.patch.object(project_api, "request_api", return_value={"id": 34, "observation_sequence": 1}) as request, \
                    mock.patch("builtins.print"):
                self.assertEqual(project_api.main(), 0)
            self.assertEqual(request.call_args.args[3]["observation"], payload)

    def test_cli_status_writers_refuse_to_race_an_active_supervisor(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "run.json"
            project_api.write_execution_state(state_path, {"task_id": 12, "run_id": 34, "run_secret": "private-run-key"})
            descriptor = project_api.acquire_execution_lock(state_path)
            try:
                with mock.patch.object(sys, "argv", ["project_api.py", "execution-report", "--task-id", "12",
                        "--run-id", "34", "--state", str(state_path), "--status", "failed", "--summary", "stopped"]), \
                        mock.patch.object(project_api, "load_config", return_value=self.config), \
                        mock.patch.object(project_api, "request_api") as request, mock.patch("builtins.print"):
                    self.assertEqual(project_api.main(), 1)
                request.assert_not_called()
            finally:
                project_api.os.close(descriptor)

    def test_execution_report_keeps_secret_out_of_payload_and_clears_terminal_secret(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "run.json"
            project_api.write_execution_state(state_path, {
                "task_id": 12,
                "run_id": 34,
                "run_secret": "private-run-key",
            })
            calls = []

            def request(_config, method, path, params, **kwargs):
                calls.append((method, path, params, kwargs))
                return {"id": 34, "status": "succeeded"}

            with mock.patch.object(sys, "argv", [
                "project_api.py", "execution-report", "--task-id", "12", "--run-id", "34",
                "--state", str(state_path), "--status", "succeeded", "--summary", "验证完成",
            ]), mock.patch.object(project_api, "load_config", return_value=self.config), \
                    mock.patch.object(project_api, "request_api", side_effect=request), \
                    mock.patch("builtins.print"):
                self.assertEqual(project_api.main(), 0)

            _, _, payload, options = calls[0]
            self.assertEqual(options["profile"], "agent")
            self.assertEqual(options["extra_headers"]["X-YY-Run-Secret"], "private-run-key")
            self.assertNotIn("private-run-key", json.dumps(payload))
            saved = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertIsNone(saved["run_secret"])
            self.assertEqual(saved["last_report"]["status"], "succeeded")

    def test_execution_report_reuses_key_for_retry_and_new_key_for_later_identical_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "run.json"
            project_api.write_execution_state(state_path, {
                "task_id": 12,
                "run_id": 34,
                "run_secret": "private-run-key",
            })
            calls = []
            attempts = 0

            def request(_config, _method, _path, params, **_kwargs):
                nonlocal attempts
                calls.append(params)
                attempts += 1
                if attempts == 1:
                    raise project_api.ProjectApiError("simulated network interruption")
                return {"id": 34, "status": "running"}

            for expected_result in (1, 0, 0):
                with mock.patch.object(sys, "argv", [
                    "project_api.py", "execution-report", "--task-id", "12", "--run-id", "34",
                    "--state", str(state_path), "--status", "running", "--summary", "继续验证",
                ]), mock.patch.object(project_api, "load_config", return_value=self.config), \
                        mock.patch.object(project_api, "request_api", side_effect=request), \
                        mock.patch("builtins.print"):
                    self.assertEqual(project_api.main(), expected_result)

            self.assertEqual(calls[0]["event_key"], calls[1]["event_key"])
            self.assertNotEqual(calls[1]["event_key"], calls[2]["event_key"])
            self.assertEqual(state_path.stat().st_mode & 0o777, 0o600)

    def test_execution_report_does_not_reach_server_if_event_key_cannot_be_saved(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "run.json"
            project_api.write_execution_state(state_path, {
                "task_id": 12,
                "run_id": 34,
                "run_secret": "private-run-key",
            })
            with mock.patch.object(sys, "argv", [
                "project_api.py", "execution-report", "--task-id", "12", "--run-id", "34",
                "--state", str(state_path), "--status", "running", "--summary", "验证中",
            ]), mock.patch.object(project_api, "load_config", return_value=self.config), \
                    mock.patch.object(project_api, "write_execution_state", side_effect=OSError("disk full")), \
                    mock.patch.object(project_api, "request_api") as request, \
                    mock.patch("builtins.print"):
                self.assertEqual(project_api.main(), 1)

            request.assert_not_called()
            saved = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["run_secret"], "private-run-key")
            self.assertNotIn("pending_report", saved)

    def test_definitive_server_rejection_clears_stale_run_secret_and_report_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "run.json"
            project_api.write_execution_state(state_path, {
                "task_id": 12,
                "run_id": 34,
                "run_secret": "private-run-key",
                "pending_report": {
                    "status": "running",
                    "summary": "stale run",
                    "event_key": "skill:34:stale-event",
                },
            })
            rejection = project_api.ProjectApiError(
                "执行身份已失效或未获授权 private-run-key", server_rejected=True,
            )
            output = []
            with mock.patch.object(sys, "argv", [
                "project_api.py", "execution-report", "--task-id", "12", "--run-id", "34",
                "--state", str(state_path), "--status", "running", "--summary", "stale run",
            ]), mock.patch.object(project_api, "load_config", return_value=self.config), \
                    mock.patch.object(project_api, "request_api", side_effect=rejection), \
                    mock.patch("builtins.print", side_effect=lambda value, **_kwargs: output.append(value)):
                self.assertEqual(project_api.main(), 1)

            saved = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertIsNone(saved["run_secret"])
            self.assertNotIn("pending_report", saved)
            self.assertEqual(saved["last_report_rejection"]["message"], "执行身份已失效或未获授权 [redacted]")
            self.assertTrue(saved["last_report_rejection"]["terminal"])
            self.assertNotIn("private-run-key", "\n".join(output))
            self.assertEqual(stat.S_IMODE(state_path.stat().st_mode), 0o600)

    def test_nonterminal_report_rejection_keeps_valid_secret_and_uses_a_new_key_after_correction(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "run.json"
            project_api.write_execution_state(state_path, {
                "task_id": 12,
                "run_id": 34,
                "run_secret": "private-run-key",
            })
            calls = []

            def request(_config, _method, _path, params, **kwargs):
                calls.append((params, kwargs))
                if len(calls) == 1:
                    raise project_api.ProjectApiError("回报摘要超过允许长度", server_rejected=True)
                return {"id": 34, "status": "running"}

            with mock.patch.object(sys, "argv", [
                "project_api.py", "execution-report", "--task-id", "12", "--run-id", "34",
                "--state", str(state_path), "--status", "running", "--summary", "过长摘要",
            ]), mock.patch.object(project_api, "load_config", return_value=self.config), \
                    mock.patch.object(project_api, "request_api", side_effect=request), \
                    mock.patch("builtins.print"):
                self.assertEqual(project_api.main(), 1)

            rejected = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(rejected["run_secret"], "private-run-key")
            self.assertNotIn("pending_report", rejected)
            self.assertFalse(rejected["last_report_rejection"]["terminal"])

            with mock.patch.object(sys, "argv", [
                "project_api.py", "execution-report", "--task-id", "12", "--run-id", "34",
                "--state", str(state_path), "--status", "running", "--summary", "修正后的摘要",
            ]), mock.patch.object(project_api, "load_config", return_value=self.config), \
                    mock.patch.object(project_api, "request_api", side_effect=request), \
                    mock.patch("builtins.print"):
                self.assertEqual(project_api.main(), 0)

            saved = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["run_secret"], "private-run-key")
            self.assertEqual(saved["last_report"]["summary"], "修正后的摘要")
            self.assertNotIn("last_report_rejection", saved)
            self.assertNotEqual(calls[0][0]["event_key"], calls[1][0]["event_key"])
            self.assertEqual(calls[0][1]["extra_headers"]["X-YY-Run-Secret"], "private-run-key")
            self.assertEqual(calls[1][1]["extra_headers"]["X-YY-Run-Secret"], "private-run-key")

    def test_execution_target_forwards_optional_report_run_id_and_sync(self):
        calls = []

        def request(_config, method, path, params, **kwargs):
            calls.append((method, path, params, kwargs))
            return {"ok": True}

        commands = [
            ["project_api.py", "execution-target", "--task-id", "12", "--revision", "4",
             "--head-sha", "abc123", "--pull-number", "78"],
            ["project_api.py", "execution-target", "--task-id", "12", "--revision", "4",
             "--head-sha", "abc123", "--pull-number", "78", "--reported-run-id", "34"],
            ["project_api.py", "execution-sync", "--task-id", "12"],
        ]
        for argv in commands:
            with mock.patch.object(sys, "argv", argv), \
                    mock.patch.object(project_api, "load_config", return_value=self.config), \
                    mock.patch.object(project_api, "request_api", side_effect=request), \
                    mock.patch("builtins.print"):
                self.assertEqual(project_api.main(), 0)

        self.assertEqual(calls, [
            ("POST", "/api/project/execution/target", {
                "task_id": 12, "revision": 4, "head_sha": "abc123", "pull_number": 78,
            }, {}),
            ("POST", "/api/project/execution/target", {
                "task_id": 12, "revision": 4, "head_sha": "abc123", "pull_number": 78,
                "reported_run_id": 34,
            }, {}),
            ("POST", "/api/project/execution/sync", {"task_id": 12}, {}),
        ])

    def test_execution_target_surfaces_stale_report_rejection(self):
        calls = []

        def request(_config, method, path, params, **_kwargs):
            calls.append((method, path, params))
            raise project_api.ProjectApiError("交付信息已变化，请刷新后重新核对执行报告", server_rejected=True)

        with mock.patch.object(sys, "argv", [
            "project_api.py", "execution-target", "--task-id", "12", "--revision", "4",
            "--head-sha", "abc123", "--pull-number", "78", "--reported-run-id", "34",
        ]), mock.patch.object(project_api, "load_config", return_value=self.config), \
                mock.patch.object(project_api, "request_api", side_effect=request), \
                mock.patch("builtins.print"):
            self.assertEqual(project_api.main(), 1)

        self.assertEqual(calls, [(
            "POST", "/api/project/execution/target", {
                "task_id": 12, "revision": 4, "head_sha": "abc123", "pull_number": 78,
                "reported_run_id": 34,
            },
        )])

    def test_execution_report_rejects_mismatched_state_binding(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "run.json"
            project_api.write_execution_state(state_path, {
                "task_id": 99,
                "run_id": 34,
                "run_secret": "private-run-key",
            })
            with mock.patch.object(sys, "argv", [
                "project_api.py", "execution-report", "--task-id", "12", "--run-id", "34",
                "--state", str(state_path), "--status", "running", "--summary", "继续",
            ]), mock.patch.object(project_api, "load_config", return_value=self.config), \
                    mock.patch.object(project_api, "request_api") as request, \
                    mock.patch("builtins.print"):
                self.assertEqual(project_api.main(), 1)
            request.assert_not_called()

    def test_execution_token_profile_requires_both_credentials(self):
        with self.assertRaisesRegex(project_api.ProjectApiError, "缺少 Agent 执行令牌配置"):
            project_api.request_api({"url": "https://project.example", "access_key": "ak", "secret_key": "sk"},
                                    "GET", "/api/project/execution/one", {"task_id": 12}, profile="agent")

    def test_extra_headers_cannot_override_signature_headers(self):
        with self.assertRaisesRegex(project_api.ProjectApiError, "不能覆盖签名或认证字段"):
            project_api.request_api(
                self.config, "GET", "/api/project/execution/one", {"task_id": 12},
                profile="agent", extra_headers={"x-yy-signature": "forged"},
            )

    def test_execution_state_rejects_broad_file_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "run.json"
            state_path.write_text(json.dumps({"task_id": 12, "run_id": 34, "run_secret": "private-run-key"}), encoding="utf-8")
            state_path.chmod(0o644)
            with self.assertRaisesRegex(project_api.ProjectApiError, "必须限制为当前用户读取"):
                project_api.read_execution_state(state_path)


if __name__ == "__main__":
    unittest.main()
