import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import project_api  # noqa: E402
import project_execution_observation as observation  # noqa: E402


class ProjectExecutionObservationTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.state_path = self.root / "run.json"
        self.usage_path = self.root / "usage.json"
        self.state = {"task_id": 12, "run_id": 34, "run_secret": "private-run-secret",
                      "observation_secret": "private-observation-secret", "observation_sequence": 0}
        project_api.write_execution_state(self.state_path, self.state)

    def tearDown(self):
        self.temporary.cleanup()

    def usage_file(self, usage=None, **changes):
        value = {"task_id": 12, "run_id": 34, "usage": usage or {"total_tokens": 0, "cost_microusd": None}}
        value.update(changes)
        self.usage_path.write_text(json.dumps(value), encoding="utf-8")
        self.usage_path.chmod(0o600)
        return self.usage_path

    def monitor(self, **changes):
        return observation.UsageMonitor(self.usage_path, 12, 34, timeout=30, **changes)

    @staticmethod
    def stop(reason="project_paused"):
        return {"reason": reason, "host_interrupt": "unavailable", "process_group_exited": True, "exit_code": -15}

    def test_usage_file_is_bound_private_and_preserves_unknowns(self):
        self.usage_file()
        monitor = self.monitor(required=("total_tokens",))
        self.assertEqual(monitor.sample(), {"total_tokens": 0, "cost_microusd": None})
        self.assertFalse(monitor.final)
        self.assertEqual(stat.S_IMODE(self.usage_path.stat().st_mode), 0o600)
        self.usage_file(run_id=35)
        with self.assertRaises(observation.ObservationError):
            monitor.sample()

    def test_usage_rejects_coercions_unknown_keys_missing_metrics_and_duplicate_json_fields(self):
        for usage in ({"total_tokens": True}, {"total_tokens": "10"}, {"total_tokens": -1},
                      {"total_tokens": 1.0}, {"total_tokens": observation.MAX_COUNTER + 1},
                      {"total_tokens": 0, "billing_verified": True}, {"total_tokens": None}, {}):
            with self.subTest(usage=usage):
                self.usage_file(usage)
                if usage == {}:
                    self.usage_path.write_text('{"task_id":12,"run_id":34,"usage":{}}')
                with self.assertRaises(observation.ObservationError):
                    self.monitor(required=("total_tokens",)).sample()
        self.usage_path.write_text('{"task_id":12,"task_id":13,"run_id":34,"usage":{"total_tokens":0}}')
        with self.assertRaisesRegex(observation.ObservationError, "重复字段"):
            self.monitor().sample()

    def test_usage_rejects_symlink_directory_fifo_permissions_and_oversized_data(self):
        target = self.root / "target.json"
        target.write_text("{}")
        target.chmod(0o600)
        self.usage_path.symlink_to(target)
        with self.assertRaises(observation.ObservationError):
            self.monitor().sample()
        self.usage_path.unlink()
        self.usage_path.mkdir(mode=0o700)
        with self.assertRaises(observation.ObservationError):
            self.monitor().sample()
        self.usage_path.rmdir()
        os.mkfifo(self.usage_path, 0o600)
        with self.assertRaises(observation.ObservationError):
            self.monitor().sample()
        self.usage_path.unlink()
        self.usage_file().chmod(0o644)
        with self.assertRaises(observation.ObservationError):
            self.monitor().sample()
        self.usage_path.chmod(0o600)
        self.usage_path.write_bytes(b"x" * 65_537)
        with self.assertRaises(observation.ObservationError):
            self.monitor().sample()

    def test_usage_cannot_decrease_remove_a_metric_or_undo_final(self):
        self.usage_file({"total_tokens": 10, "cost_microusd": 5})
        monitor = self.monitor()
        monitor.sample()
        for usage in ({"total_tokens": 9, "cost_microusd": 5}, {"total_tokens": None, "cost_microusd": 5},
                      {"total_tokens": 10}):
            self.usage_file(usage)
            with self.assertRaises(observation.ObservationError):
                monitor.sample()
        self.usage_file({"total_tokens": 10, "cost_microusd": 5}, final=True)
        monitor.sample()
        self.usage_file({"total_tokens": 11, "cost_microusd": 5}, final=True)
        with self.assertRaises(observation.ObservationError):
            monitor.sample()

    def test_freshness_uses_monotonic_time_after_first_sample(self):
        self.usage_file()
        monitor = self.monitor()
        with mock.patch.object(observation.time, "monotonic", return_value=100):
            monitor.sample()
        with mock.patch.object(observation.time, "monotonic", return_value=131), \
                mock.patch.object(observation.time, "time", return_value=time.time() - 10000):
            with self.assertRaisesRegex(observation.ObservationError, "长时间未更新"):
                monitor.sample()

    def test_final_file_can_be_settled_later_without_faking_a_current_heartbeat(self):
        self.usage_file({"total_tokens": 12, "cost_microusd": None}, final=True)
        old = time.time() - 3600
        os.utime(self.usage_path, (old, old))
        self.assertEqual(self.monitor().sample()["total_tokens"], 12)

    def test_outbox_is_durable_and_coalesces_without_modifying_the_uncertain_first_request(self):
        observation.queue_observation(self.state_path, self.state, usage={"total_tokens": 1})
        first = dict(self.state["observation_outbox"][0])
        observation.queue_observation(self.state_path, self.state, usage={"total_tokens": 2})
        observation.queue_observation(self.state_path, self.state, usage={"total_tokens": 3}, stop=self.stop())
        saved = project_api.read_execution_state(self.state_path)
        self.assertEqual(len(saved["observation_outbox"]), 2)
        self.assertEqual(saved["observation_outbox"][0], first)
        self.assertEqual(saved["observation_outbox"][1]["sequence"], 2)
        self.assertEqual(saved["observation_outbox"][1]["usage"]["total_tokens"], 3)
        self.assertTrue(saved["observation_outbox"][1]["stop"]["process_group_exited"])

    def test_lost_response_retains_exact_payload_and_sequence_for_retry(self):
        observation.queue_observation(self.state_path, self.state, usage={"total_tokens": 10}, stop=self.stop())
        first = project_api.read_execution_state(self.state_path)["observation_outbox"][0]
        with mock.patch.object(project_api, "request_api", side_effect=project_api.ProjectApiError("response lost")):
            with self.assertRaises(observation.ObservationError):
                observation.flush_observations({}, self.state_path, self.state)
        self.assertEqual(project_api.read_execution_state(self.state_path)["observation_outbox"][0], first)
        with mock.patch.object(project_api, "request_api", return_value={"id": 34, "observation_sequence": 1}) as request:
            observation.flush_observations({}, self.state_path, self.state)
        self.assertEqual(request.call_args.args[3]["observation"], first)
        self.assertEqual(request.call_args.kwargs["extra_headers"], {"X-YY-Observation-Secret": "private-observation-secret"})
        self.assertNotIn("private-observation-secret", json.dumps(request.call_args.args[3]))
        self.assertEqual(self.state["observation_outbox"], [])

    def test_acknowledgement_write_failure_keeps_the_same_recoverable_disk_outbox(self):
        observation.queue_observation(self.state_path, self.state, stop=self.stop())
        disk = self.state_path.read_bytes()
        with mock.patch.object(project_api, "request_api", return_value={"id": 34, "observation_sequence": 1}), \
                mock.patch.object(project_api, "write_execution_state", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                observation.flush_observations({}, self.state_path, self.state)
        self.assertEqual(self.state_path.read_bytes(), disk)
        self.assertEqual(self.state["observation_outbox"][0]["sequence"], 1)
        self.assertEqual(self.state["observation_sequence"], 0)

    def test_no_request_is_sent_if_outbox_cannot_be_saved(self):
        with mock.patch.object(project_api, "write_execution_state", side_effect=OSError("disk full")), \
                mock.patch.object(project_api, "request_api") as request:
            with self.assertRaises(OSError):
                observation.queue_observation(self.state_path, self.state, stop=self.stop())
        request.assert_not_called()
        self.assertNotIn("observation_outbox", self.state)

    def test_wrong_run_or_sequence_in_response_does_not_drop_the_receipt(self):
        observation.queue_observation(self.state_path, self.state, stop=self.stop())
        for result in ({"id": 35, "observation_sequence": 1}, {"id": 34, "observation_sequence": 2},
                       {"id": 34, "observation_sequence": True}, None):
            with mock.patch.object(project_api, "request_api", return_value=result):
                with self.assertRaises(observation.ObservationError):
                    observation.flush_observations({}, self.state_path, self.state)
            self.assertEqual(len(self.state["observation_outbox"]), 1)

    def test_partial_stop_can_be_settled_once_without_changing_the_stop(self):
        observation.queue_observation(self.state_path, self.state, usage={"total_tokens": 10}, stop=self.stop())
        with mock.patch.object(project_api, "request_api", return_value={"id": 34, "observation_sequence": 1}):
            observation.flush_observations({}, self.state_path, self.state)
        observation.queue_observation(self.state_path, self.state,
            usage={"total_tokens": 12, "cost_microusd": None}, usage_final=True)
        pending = self.state["observation_outbox"][0]
        self.assertEqual(pending["stop"], self.stop())
        self.assertEqual(pending["sequence"], 2)
        with self.assertRaises(observation.ObservationError):
            observation.queue_observation(self.state_path, self.state, usage={"total_tokens": 13})

    def test_final_usage_without_an_exit_receipt_is_rejected_before_persistence(self):
        before = self.state_path.read_bytes()
        with self.assertRaisesRegex(observation.ObservationError, "进程已退出"):
            observation.queue_observation(self.state_path, self.state,
                usage={"total_tokens": 12, "cost_microusd": None}, usage_final=True)
        self.assertEqual(self.state_path.read_bytes(), before)
        self.assertNotIn("observation_outbox", self.state)

    def test_server_errors_redact_both_runtime_secrets(self):
        observation.queue_observation(self.state_path, self.state, stop=self.stop())
        error = "private-run-secret and private-observation-secret"
        with mock.patch.object(project_api, "request_api", side_effect=project_api.ProjectApiError(error)):
            with self.assertRaises(observation.ObservationError) as caught:
                observation.flush_observations({}, self.state_path, self.state)
        self.assertNotIn("private-run-secret", str(caught.exception))
        self.assertNotIn("private-observation-secret", str(caught.exception))

    def test_stop_payload_does_not_accept_private_output_or_untyped_values(self):
        for change in ({"reason": ["project_paused"]}, {"host_interrupt": {}}, {"process_group_exited": "true"},
                       {"exit_code": True}, {"raw_output": "private output"}):
            with self.assertRaises(observation.ObservationError):
                observation.validate_stop({**self.stop(), **change})


if __name__ == "__main__":
    unittest.main()
