import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import maintenance_notify


class MaintenanceNotificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = self.root / "feishu.env"
        self.config.write_text(
            "TESTER_FEISHU_WEBHOOK_URL=https://open.feishu.cn/open-apis/bot/v2/hook/fixture\n"
            "TESTER_FEISHU_SECRET=private-fixture\n",
            encoding="utf-8",
        )
        self.config.chmod(0o600)

    def test_private_feishu_config_is_parsed_without_printing_values(self):
        value = maintenance_notify.read_feishu_config(self.config)
        self.assertEqual(value["TESTER_FEISHU_SECRET"], "private-fixture")

    def test_invalid_feishu_hosts_are_rejected(self):
        self.config.write_text("TESTER_FEISHU_WEBHOOK_URL=https://attacker.example/hook\n")
        with self.assertRaisesRegex(ValueError, "invalid"):
            maintenance_notify.read_feishu_config(self.config)

    def test_report_explains_analysis_and_delivery_state(self):
        report = maintenance_notify.render_report({
            "run": "2026-12-26T19-00-01Z-ab12cd34",
            "checked_at": "2026-12-26T19:10:00+00:00",
            "mode": "repair",
            "status": "completed",
            "items": [{
                "project": "book", "kind": "failure", "status": "no_change",
                "result": {
                    "status": "blocked", "classification": "unresolved",
                    "summary": "Failure output is missing.",
                    "root_cause": "Cannot distinguish service failure from a product defect.",
                    "proposed_changes": [], "limitations": ["No fresh E2E evidence."],
                },
            }],
            "selected": [{"project": "book", "kind": "failure"}],
        }, 0)
        self.assertIn("2026-12-27 03:10:00", report)
        self.assertIn("book · failure", report)
        self.assertIn("Cannot distinguish", report)
        self.assertIn("No fresh E2E evidence", report)
        self.assertIn("仅当候选修复", report)

    def test_report_is_bounded(self):
        report = maintenance_notify.render_report({
            "run": "fixture", "status": "completed", "items": [{
                "project": "book", "kind": "failure", "result": {
                    "summary": "x" * 20000,
                },
            }],
        }, 0)
        self.assertLessEqual(len(report), maintenance_notify.MAX_REPORT_CHARS)

    def test_scheduled_run_id_time_is_rendered_in_beijing_timezone(self):
        self.assertEqual(
            maintenance_notify.beijing_time("2026-12-25T19-00-01Z-c6c0cf33"),
            "2026-12-26 03:00:01",
        )

    def test_notification_uses_deployer_common_and_existing_tester_credentials(self):
        common = self.root / "common.sh"
        common.write_text("# trusted Deployer notify fixture\n")
        with patch.object(maintenance_notify.subprocess, "run") as run:
            run.return_value.returncode = 0
            maintenance_notify.send_via_deployer(
                common, self.config, "default_notify", "[Tester维护]", "maintenance result",
            )
        command = run.call_args.args[0]
        environment = run.call_args.kwargs["env"]
        self.assertEqual(command[0:3], ["/bin/bash", "-c", 'source "$1"; send_feishu_message "$2" "$3"'])
        self.assertEqual(command[3:], ["yeying-tester-notify", str(common), "default_notify", "maintenance result"])
        self.assertEqual(environment["DEFAULT_NOTIFY_WEBHOOK_URL"], "https://open.feishu.cn/open-apis/bot/v2/hook/fixture")
        self.assertEqual(environment["DEFAULT_NOTIFY_SECRET"], "private-fixture")
        self.assertEqual(environment["DEFAULT_NOTIFY_PREFIX"], "[Tester维护]")
        self.assertEqual(environment["FEISHU_NOTIFY_CONFIG_LOADED"], "true")

    def test_notification_failure_does_not_echo_command_output_or_credentials(self):
        common = self.root / "common.sh"
        common.write_text("# trusted Deployer notify fixture\n")
        with patch.object(maintenance_notify.subprocess, "run") as run:
            run.return_value.returncode = 1
            run.return_value.stdout = "private webhook data"
            run.return_value.stderr = "private webhook data"
            with self.assertRaisesRegex(RuntimeError, "command failed") as error:
                maintenance_notify.send_via_deployer(
                    common, self.config, "default_notify", "[Tester维护]", "maintenance result",
                )
        self.assertNotIn("private webhook data", str(error.exception))


if __name__ == "__main__":
    unittest.main()
