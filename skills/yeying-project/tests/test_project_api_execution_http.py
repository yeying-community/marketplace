import hashlib
import hmac
import json
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qsl, urlencode, urlsplit


SCRIPTS = Path(__file__).parents[1] / "scripts"
PROJECT_API = SCRIPTS / "project_api.py"
PROJECT_AK = "local-project-ak"
PROJECT_SK = "local-project-sk"
AGENT_AK = "local-agent-ak"
AGENT_SK = "local-agent-sk"
RUN_SECRET = "local-run-secret"
OBSERVATION_SECRET = "local-observation-secret"
SIGNATURE_VECTOR = "fd834aae9d9ba1577e35d603aa6a6f98a66368d71628ac49b8666299097b6bf1"
SIGNATURE_VECTOR_SECRET = "python-skill-contract-secret"

sys.path.insert(0, str(SCRIPTS))
import project_api  # noqa: E402


class ExecutionApiHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        return

    def _payload(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        return raw, json.loads(raw.decode("utf-8")) if raw else {}

    def _verify_signature(self, raw_body):
        path = urlsplit(self.path).path
        profile = "project" if path == "/api/project/execution/request" else "agent"
        access_key, secret_key = (
            (PROJECT_AK, PROJECT_SK) if profile == "project" else (AGENT_AK, AGENT_SK)
        )
        query_items = parse_qsl(urlsplit(self.path).query, keep_blank_values=True)
        query = urlencode(sorted(query_items))
        canonical = "\n".join([
            self.command,
            path,
            query,
            hashlib.sha256(raw_body).hexdigest(),
            self.headers.get("X-YY-Timestamp", ""),
            self.headers.get("X-YY-Nonce", ""),
        ])
        derived_key = hashlib.sha256(secret_key.encode("utf-8")).hexdigest().encode("ascii")
        expected = hmac.new(derived_key, canonical.encode("utf-8"), hashlib.sha256).hexdigest()
        valid = (
            self.headers.get("X-YY-AK") == access_key
            and hmac.compare_digest(self.headers.get("X-YY-Signature", ""), expected)
        )
        self.server.state["requests"].append({
            "method": self.command,
            "path": path,
            "profile": profile,
            "ak": self.headers.get("X-YY-AK"),
            "query": query_items,
            "signature_valid": valid,
            "run_secret_header": self.headers.get("X-YY-Run-Secret"),
            "observation_secret_header": self.headers.get("X-YY-Observation-Secret"),
        })
        return valid

    def _send_json(self, data):
        body = json.dumps({"ret": 1, "data": data}, separators=(",", ":")).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_api_error(self, message):
        body = json.dumps({"ret": 0, "msg": message, "data": []}, separators=(",", ":")).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        valid = self._verify_signature(b"")
        if not valid:
            self._send_json({"error": "invalid signature"})
            return

        path = urlsplit(self.path).path
        responses = {
            "/api/project/task/one": {"id": 12, "dialog_id": 56, "name": "isolated execution"},
            "/api/project/task/content": {"content": "Verify one bounded execution."},
            "/api/project/task/flow": [],
            "/api/project/task/files": [],
            "/api/project/execution/one": {"task_id": 12, "revision": 4, "runs": []},
            "/api/dialog/msg/list": [],
        }
        self._send_json(responses.get(path, {"error": "unexpected path"}))

    def _drop_response(self):
        self.close_connection = True
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.connection.close()

    def do_POST(self):
        raw, payload = self._payload()
        valid = self._verify_signature(raw)
        if not valid:
            self._send_json({"error": "invalid signature"})
            return

        path = urlsplit(self.path).path
        if path == "/api/project/execution/request":
            self._send_json({"id": 34, "task_revision": payload["revision"]})
            return

        if path == "/api/project/execution/claim":
            claim_id = payload["claim_id"]
            claims = self.server.state["claims"]
            claims.setdefault(claim_id, {
                "task_id": payload["task_id"],
                "run_id": payload["run_id"],
                "identity": payload["identity"],
                "run_secret": RUN_SECRET,
            })
            if not self.server.state["claim_response_dropped"]:
                self.server.state["claim_response_dropped"] = True
                self._drop_response()
                return
            self._send_json({
                "run": {"id": payload["run_id"], "status": "running"},
                "run_secret": claims[claim_id]["run_secret"],
                "observation_secret": OBSERVATION_SECRET,
            })
            return

        if path == "/api/project/execution/observe":
            if self.headers.get("X-YY-Observation-Secret") != OBSERVATION_SECRET:
                self._send_api_error("执行观察凭据已失效或未获授权")
                return
            observation = payload["observation"]
            sequence = observation["sequence"]
            self.server.state["observation_deliveries"].append(observation)
            existing = self.server.state["observations"].get(sequence)
            if existing is not None and existing != observation:
                self._send_api_error("执行观察序号已过期或内容冲突")
                return
            self.server.state["observations"].setdefault(sequence, observation)
            if not self.server.state["observation_response_dropped"]:
                self.server.state["observation_response_dropped"] = True
                self._drop_response()
                return
            self._send_json({"id": payload["run_id"], "observation_sequence": sequence})
            return

        if path == "/api/project/execution/report":
            if self.server.state["reject_report"]:
                self.server.state["reject_report"] = False
                self._send_api_error("执行身份已失效或未获授权")
                return
            event_key = payload["event_key"]
            report = {
                "event_key": event_key,
                "status": payload["status"],
                "summary": payload["summary"],
                "run_secret_header": self.headers.get("X-YY-Run-Secret"),
                "secret_in_body": RUN_SECRET in raw.decode("utf-8"),
            }
            self.server.state["report_deliveries"].append(report)
            existing = self.server.state["report_events"].get(event_key)
            if existing is not None and existing != (report["status"], report["summary"]):
                self._send_json({"error": "event key reused with different content"})
                return
            self.server.state["report_events"].setdefault(
                event_key, (report["status"], report["summary"])
            )
            if not self.server.state["report_response_dropped"]:
                self.server.state["report_response_dropped"] = True
                self._drop_response()
                return
            self._send_json({"id": payload["run_id"], "status": payload["status"]})
            return

        self._send_json({"error": "unexpected path"})


class ProjectApiExecutionHttpTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.config = self.root / "config.toml"
        self.config.write_text(
            "\n".join([
                "[project]",
                'url = "http://127.0.0.1:0"',
                f'access_key = "{PROJECT_AK}"',
                f'secret_key = "{PROJECT_SK}"',
                "",
                "[agent]",
                f'access_key = "{AGENT_AK}"',
                f'secret_key = "{AGENT_SK}"',
                "",
            ]),
            encoding="utf-8",
        )
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), ExecutionApiHandler)
        self.server.state = {
            "requests": [],
            "claims": {},
            "claim_response_dropped": False,
            "report_deliveries": [],
            "report_events": {},
            "report_response_dropped": False,
            "reject_report": False,
            "observations": {},
            "observation_deliveries": [],
            "observation_response_dropped": False,
        }
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()
        self.config.write_text(
            self.config.read_text(encoding="utf-8").replace(
                "http://127.0.0.1:0", f"http://127.0.0.1:{self.server.server_port}"
            ),
            encoding="utf-8",
        )
        self.config.chmod(0o600)
        self.state_path = self.root / "run-34.json"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.server_thread.join(timeout=2)
        self.temp_dir.cleanup()

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(PROJECT_API), "--config", str(self.config), *args],
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    def test_real_http_claim_and_report_recover_after_lost_responses(self):
        context = self.run_cli("execution-one", "--task-id", "12")
        self.assertEqual(context.returncode, 0, context.stderr)
        self.assertIn('"dialog_id": 56', context.stdout)

        request = self.run_cli("execution-request", "--task-id", "12", "--revision", "4")
        self.assertEqual(request.returncode, 0, request.stderr)

        claim_args = (
            "execution-claim", "--task-id", "12", "--run-id", "34", "--state", str(self.state_path),
            "--source-tool", "codex", "--model", "gpt-test", "--session-id", "thread-1",
        )
        first_claim = self.run_cli(*claim_args)
        self.assertNotEqual(first_claim.returncode, 0)
        self.assertNotIn(RUN_SECRET, first_claim.stdout + first_claim.stderr)
        pending_claim = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertTrue(pending_claim["claim_request_id"])
        self.assertNotIn("run_secret", pending_claim)

        second_claim = self.run_cli(*claim_args)
        self.assertEqual(second_claim.returncode, 0, second_claim.stderr)
        self.assertNotIn(RUN_SECRET, second_claim.stdout + second_claim.stderr)
        claimed = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(claimed["run_secret"], RUN_SECRET)
        self.assertEqual(self.state_path.stat().st_mode & 0o777, 0o600)

        report_args = (
            "execution-report", "--task-id", "12", "--run-id", "34", "--state", str(self.state_path),
            "--status", "running", "--summary", "恢复后继续执行",
        )
        first_report = self.run_cli(*report_args)
        self.assertNotEqual(first_report.returncode, 0)
        pending_report = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertTrue(pending_report["pending_report"]["event_key"])
        self.assertEqual(pending_report["run_secret"], RUN_SECRET)

        second_report = self.run_cli(*report_args)
        self.assertEqual(second_report.returncode, 0, second_report.stderr)
        running_event = json.loads(self.state_path.read_text(encoding="utf-8"))["last_report"]
        self.assertEqual(running_event["status"], "running")
        self.assertNotIn("pending_report", json.loads(self.state_path.read_text(encoding="utf-8")))

        repeated_report = self.run_cli(*report_args)
        self.assertEqual(repeated_report.returncode, 0, repeated_report.stderr)

        finish = self.run_cli(
            "execution-report", "--task-id", "12", "--run-id", "34", "--state", str(self.state_path),
            "--status", "succeeded", "--summary", "验证完成",
        )
        self.assertEqual(finish.returncode, 0, finish.stderr)
        finished = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertIsNone(finished["run_secret"])
        self.assertEqual(finished["last_report"]["status"], "succeeded")

        requests = self.server.state["requests"]
        self.assertTrue(all(request["signature_valid"] for request in requests))
        self.assertEqual(
            [
                (request["path"], request["ak"])
                for request in requests
                if request["path"] in {
                    "/api/project/execution/request", "/api/project/execution/claim",
                }
            ],
            [
                ("/api/project/execution/request", PROJECT_AK),
                ("/api/project/execution/claim", AGENT_AK),
                ("/api/project/execution/claim", AGENT_AK),
            ],
        )
        claim_requests = [r for r in requests if r["path"] == "/api/project/execution/claim"]
        self.assertEqual(claim_requests[0]["path"], claim_requests[1]["path"])
        self.assertEqual(len(self.server.state["claims"]), 1)
        claim = next(iter(self.server.state["claims"].values()))
        self.assertEqual(claim["identity"], {
            "client": "codex", "model": "gpt-test", "session_id": "thread-1",
        })
        message_read = next(r for r in requests if r["path"] == "/api/dialog/msg/list")
        self.assertIn(("task_id", "12"), message_read["query"])
        self.assertIn(("dialog_id", "56"), message_read["query"])
        reports = self.server.state["report_deliveries"]
        self.assertEqual(reports[0]["event_key"], reports[1]["event_key"])
        self.assertNotEqual(reports[1]["event_key"], reports[2]["event_key"])
        self.assertNotEqual(reports[2]["event_key"], reports[3]["event_key"])
        self.assertTrue(all(report["run_secret_header"] == RUN_SECRET for report in reports))
        self.assertTrue(all(not report["secret_in_body"] for report in reports))
        self.assertEqual(len(self.server.state["report_events"]), 3)

    def test_definitive_report_rejection_clears_stale_secret_and_retry_key(self):
        self.server.state["reject_report"] = True
        project_api.write_execution_state(self.state_path, {
            "task_id": 12,
            "run_id": 34,
            "run_secret": RUN_SECRET,
            "pending_report": {
                "status": "running",
                "summary": "旧修订运行",
                "event_key": "skill:34:stale-event",
            },
        })

        result = self.run_cli(
            "execution-report", "--task-id", "12", "--run-id", "34", "--state", str(self.state_path),
            "--status", "running", "--summary", "旧修订运行",
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("执行身份已失效或未获授权", result.stderr)
        self.assertNotIn(RUN_SECRET, result.stdout + result.stderr)
        saved = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertIsNone(saved["run_secret"])
        self.assertNotIn("pending_report", saved)
        self.assertEqual(saved["last_report_rejection"]["message"], "执行身份已失效或未获授权")
        self.assertTrue(saved["last_report_rejection"]["terminal"])
        self.assertEqual(self.state_path.stat().st_mode & 0o777, 0o600)

    def test_signed_http_stop_receipt_recovers_after_the_server_drops_its_response(self):
        project_api.write_execution_state(self.state_path, {"task_id": 12, "run_id": 34, "run_secret": None,
            "observation_secret": OBSERVATION_SECRET, "observation_sequence": 0})
        usage_path, stop_path = self.root / "usage.json", self.root / "stop.json"
        usage_path.write_text('{"task_id":12,"run_id":34,"usage":{"total_tokens":15,"cost_microusd":null},"final":true}')
        stop_path.write_text('{"reason":"project_paused","host_interrupt":"unavailable","process_group_exited":true,"exit_code":-15}')
        usage_path.chmod(0o600)
        stop_path.chmod(0o600)
        result = self.run_cli("execution-observe", "--task-id", "12", "--run-id", "34", "--state", str(self.state_path),
            "--usage-file", str(usage_path), "--stop-file", str(stop_path))
        self.assertNotEqual(result.returncode, 0)
        saved = project_api.read_execution_state(self.state_path)
        self.assertEqual(len(saved["observation_outbox"]), 1)
        self.assertEqual(saved["observation_sequence"], 0)
        pending = saved["observation_outbox"][0]
        self.assertTrue(pending["usage_final"])
        retried = self.run_cli("execution-observe", "--task-id", "12", "--run-id", "34", "--state", str(self.state_path), "--retry")
        self.assertEqual(retried.returncode, 0, retried.stderr)
        deliveries = self.server.state["observation_deliveries"]
        self.assertEqual(deliveries, [pending, pending])
        self.assertEqual(len(self.server.state["observations"]), 1)
        self.assertEqual(project_api.read_execution_state(self.state_path)["observation_outbox"], [])
        requests = self.server.state["requests"]
        self.assertTrue(all(item["signature_valid"] for item in requests))
        self.assertTrue(all(item["observation_secret_header"] == OBSERVATION_SECRET for item in requests))
        self.assertNotIn(OBSERVATION_SECRET, result.stdout + result.stderr + retried.stdout + retried.stderr)

    def test_claim_recovers_if_run_secret_cannot_be_saved_after_server_accepts_claim(self):
        claim_id = "persisted-claim-request"
        identity = {"client": "codex", "model": "gpt-test", "session_id": "thread-2"}
        project_api.write_execution_state(self.state_path, {
            "task_id": 12,
            "run_id": 34,
            "claim_request_id": claim_id,
            "identity": identity,
        })
        self.server.state["claim_response_dropped"] = True
        original_write = project_api.write_execution_state

        def fail_secret_write(path, state):
            if state.get("run_secret"):
                raise OSError("simulated read-only state directory")
            return original_write(path, state)

        args = [
            "project_api.py", "--config", str(self.config), "execution-claim",
            "--task-id", "12", "--run-id", "34", "--state", str(self.state_path),
            "--source-tool", "codex", "--model", "gpt-test", "--session-id", "thread-2",
        ]
        with mock.patch.object(sys, "argv", args), \
                mock.patch.object(project_api, "write_execution_state", side_effect=fail_secret_write), \
                mock.patch("builtins.print"):
            self.assertEqual(project_api.main(), 1)

        pending = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(pending["claim_request_id"], claim_id)
        self.assertNotIn("run_secret", pending)
        self.assertEqual(len(self.server.state["claims"]), 1)

        with mock.patch.object(sys, "argv", args), mock.patch("builtins.print"):
            self.assertEqual(project_api.main(), 0)

        saved = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["claim_request_id"], claim_id)
        self.assertEqual(saved["run_secret"], RUN_SECRET)
        claim_requests = [
            request for request in self.server.state["requests"]
            if request["path"] == "/api/project/execution/claim"
        ]
        self.assertEqual(len(claim_requests), 2)
        self.assertEqual(list(self.server.state["claims"]), [claim_id])
        self.assertTrue(all(claim["signature_valid"] for claim in claim_requests))

    def test_report_reuses_persisted_event_key_if_final_state_write_fails(self):
        project_api.write_execution_state(self.state_path, {
            "task_id": 12,
            "run_id": 34,
            "run_secret": RUN_SECRET,
        })
        self.server.state["report_response_dropped"] = True
        original_write = project_api.write_execution_state
        write_count = 0

        def fail_final_write(path, state):
            nonlocal write_count
            write_count += 1
            if write_count == 2:
                raise OSError("simulated disk full")
            return original_write(path, state)

        args = [
            "project_api.py", "--config", str(self.config), "execution-report",
            "--task-id", "12", "--run-id", "34", "--state", str(self.state_path),
            "--status", "running", "--summary", "结果已经在服务端保存",
        ]
        with mock.patch.object(sys, "argv", args), \
                mock.patch.object(project_api, "write_execution_state", side_effect=fail_final_write), \
                mock.patch("builtins.print"):
            self.assertEqual(project_api.main(), 1)

        pending = json.loads(self.state_path.read_text(encoding="utf-8"))
        event_key = pending["pending_report"]["event_key"]
        self.assertEqual(pending["run_secret"], RUN_SECRET)
        self.assertNotIn("last_report", pending)
        self.assertEqual(len(self.server.state["report_events"]), 1)

        with mock.patch.object(sys, "argv", args), mock.patch("builtins.print"):
            self.assertEqual(project_api.main(), 0)

        saved = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["last_report"]["status"], "running")
        self.assertNotIn("pending_report", saved)
        reports = self.server.state["report_deliveries"]
        self.assertEqual([report["event_key"] for report in reports], [event_key, event_key])
        self.assertEqual(len(self.server.state["report_events"]), 1)
        self.assertTrue(all(report["run_secret_header"] == RUN_SECRET for report in reports))


class ProjectApiSignatureContractTest(unittest.TestCase):
    def test_client_matches_the_signature_fixture_accepted_by_project_php_service(self):
        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, 18, 0, 0, 0, tzinfo=tz or timezone.utc)

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return b'{"ret":1,"data":{}}'

        captured = []
        config = {
            "url": "http://127.0.0.1",
            "access_key": "unused-project-ak",
            "secret_key": "unused-project-sk",
            "agent_access_key": "python-skill-contract-ak",
            "agent_secret_key": SIGNATURE_VECTOR_SECRET,
        }
        with mock.patch.object(project_api.dt, "datetime", FixedDateTime), \
                mock.patch.object(project_api.secrets, "token_hex", return_value="python-skill-execution-one-contract-nonce"), \
                mock.patch.object(project_api.urllib.request, "urlopen", side_effect=lambda request, **_kwargs: (
                    captured.append(request) or Response()
                )):
            project_api.request_api(
                config,
                "GET",
                "/api/project/execution/one",
                {"task_id": 1},
                profile="agent",
            )

        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0].get_header("X-yy-signature"), SIGNATURE_VECTOR)


if __name__ == "__main__":
    unittest.main()
