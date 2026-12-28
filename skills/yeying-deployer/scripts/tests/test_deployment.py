import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from test_log_inspector import valid_result
import log_inspector
import notify
import project_workflow


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve() / "service account"
        self.skill = self.home / ".codex/skills/yeying-deployer"
        shutil.copytree(Path(__file__).resolve().parents[2], self.skill, ignore=shutil.ignore_patterns("__pycache__"))
        self.scripts = self.skill / "scripts"
        self.wrapper = self.scripts / "run_inspection.sh"
        self.cli = self.scripts / "deployer_workflow.py"
        self.folder = self.home / ".yeying/skills/deployer"
        self.folder.mkdir(parents=True, mode=0o700)
        self.runtime = self.folder / "runtime"
        self.path = self.folder / "config.json"
        self.notifier = self.folder / "notify.py"
        self.sent = self.home / "sent.json"
        self.notifier.write_text(
            "import json, os, sys\nfrom pathlib import Path\n"
            "Path(os.environ['HOME'], 'sent.json').write_text(json.dumps(sys.argv[1:]))\n"
            "print('private-notification-diagnostic', file=sys.stderr)\n"
            "sys.exit(int(os.environ.get('NOTIFY_EXIT', '0')))\n"
        )
        self.codex = self.home / "codex"
        self.codex.write_text("""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
if sys.argv[1:] == ["--version"]:
    print("test client")
    sys.exit()
assert "read-only" in sys.argv and "--ignore-user-config" in sys.argv
prompt = sys.stdin.read()
assert "local-secret" not in prompt
Path(os.environ["HOME"], "called").touch()
if os.environ.get("MODEL_FAIL"):
    sys.exit("token=private-model-diagnostic")
Path(sys.argv[sys.argv.index("--output-last-message")+1]).write_text(os.environ["ANSWER"])
""")
        self.codex.chmod(0o700)
        self.config = json.loads((self.scripts / "config.json.example").read_text())
        self.config.update(deploy_root="deploy", codex_command=str(self.codex), timezone="UTC",
                           notifications={"enabled": True, "script": "notify.py", "scenario": "monitor_service"})
        self.save()
        (self.folder / "modules.txt").write_text("router\n# comment\nchat\nrouter\n")
        self.date = "2026-10-22"
        self.summary = self.runtime / "results" / self.date / "summary.json"
        for module in ("router", "chat"):
            log = self.folder / "deploy" / module / "logs/error.log"
            log.parent.mkdir(parents=True)
            log.write_text(f"{self.date} 11:00:00 ERROR {module} token=local-secret\n")
        self.env = {"HOME": str(self.home), "PATH": os.path.dirname(sys.executable) + os.pathsep + os.environ["PATH"],
                    "ANSWER": json.dumps(dict(valid_result(), summary="incident token=private-summary"))}

    def save(self):
        self.path.write_text(json.dumps(self.config))
        self.path.chmod(0o600)

    def invoke(self, *args, expected=0):
        proc = subprocess.run(args, cwd=self.home, env=self.env, text=True, capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, expected, proc.stdout + proc.stderr)
        self.assertNotIn("private-notification-diagnostic", proc.stdout + proc.stderr)
        return proc

    def cli_result(self, *args, expected=0):
        return json.loads(self.invoke(sys.executable, "-B", self.cli, *args, expected=expected).stdout)

    def test_direct_install_doctor_scheduled_and_status(self):
        self.assertEqual(self.cli_result("doctor")["status"], "ready")
        self.assertEqual(self.cli_result("status")["status"], "no_runs")
        self.assertFalse(self.runtime.exists())
        proc = self.invoke(self.wrapper, "--date=" + self.date)
        output = json.loads(proc.stdout)
        self.assertEqual(output["analysis"]["status_counts"], {"success": 2})
        self.assertEqual(output["notification"], "sent")
        self.assertEqual(self.cli_result("status"), output)
        self.assertEqual((self.runtime / "state.db.last-run.json").stat().st_mode & 0o777, 0o600)
        scenario, option, body = json.loads(self.sent.read_text())
        self.assertEqual((scenario, option), ("monitor_service", "--message"))
        for value in (self.date, "成功 2", "[router]", "[chat]", "2/2"):
            self.assertIn(value, body)
        self.assertNotIn("private-summary", body)
        self.assertNotIn("local-secret", self.summary.read_text())
        self.assertTrue(self.summary.with_suffix(".md").is_file())
        self.sent.unlink()
        self.cli_result("run", "--date", self.date)
        self.assertFalse(self.sent.exists())

    def test_rehearsal_never_replaces_reports_or_calls_external_services(self):
        self.config["project"]["enabled"] = True
        self.save()
        self.summary.parent.mkdir(parents=True)
        self.summary.write_text("prior report")
        proc = self.invoke(self.wrapper, self.path, "--date", self.date, "--dry-run", "--module", "chat")
        output = json.loads(proc.stdout)
        self.assertEqual(output["analysis"]["status_counts"], {"pending": 1})
        self.assertEqual(output["analysis"]["sources"], {"chat": "ready"})
        self.assertEqual(self.summary.read_text(), "prior report")
        for path in (self.sent, self.home / "called", self.runtime / "state.db", self.runtime / "work"):
            self.assertFalse(path.exists())
        self.assertEqual(self.cli_result("status")["status"], "no_runs")

    def test_live_cursor_rehearsal_and_default_notifications_off(self):
        self.config.pop("notifications")
        self.save()
        log = self.folder / "deploy/chat/logs/error.log"
        log.write_text("ERROR widget\n")
        self.invoke(self.wrapper)
        with log.open("a") as stream:
            stream.write("ERROR widget\n")
        self.invoke(self.wrapper, "--dry-run")
        self.assertFalse(self.sent.exists())
        with sqlite3.connect(self.runtime / "state.db") as db:
            self.assertEqual(db.execute("SELECT offset FROM log_cursors WHERE module='chat'").fetchone()[0],
                             len("ERROR widget\n"))
        self.invoke(self.wrapper)
        with sqlite3.connect(self.runtime / "state.db") as db:
            self.assertEqual(db.execute("SELECT occurrences FROM daily_observations WHERE module='chat'").fetchone()[0], 2)

    def test_current_config_override_and_module_scope(self):
        alternate = self.path.rename(self.folder / "custom path.json")
        self.env["YEYING_DEPLOYER_CONFIG"] = str(alternate)
        self.invoke(self.wrapper, "--date", self.date)
        self.invoke(self.wrapper, alternate, "--dry-run")
        self.invoke(self.wrapper, "--module", "../unlisted", expected=2)

    def test_current_project_protocol_uses_deployer_identity(self):
        self.assertEqual(project_workflow.finding_marker("abc"), "[yeying-deployer:finding:abc]")
        self.assertEqual(project_workflow.DECISION_SCHEMA, "yeying.deployer.audit-decision.v1")

    def test_notification_setting_disables_implicit_external_delivery(self):
        self.config["notifications"]["enabled"] = False
        self.save()
        self.env.update(YEYING_DEPLOYER_NOTIFY_SCRIPT=str(self.notifier))
        self.invoke(self.wrapper, "--date", self.date)
        self.assertFalse(self.sent.exists())

    def test_preflight_checks_dependencies_and_rejects_unsafe_configuration(self):
        self.codex.unlink()
        self.notifier.unlink()
        report = self.cli_result("doctor", expected=2)
        self.assertEqual(len(report["problems"]), 2)
        self.config["sandbox"] = "workspace-write"
        self.save()
        self.invoke(self.wrapper, expected=2)
        self.assertFalse(self.runtime.exists())

    def test_lock_and_early_failure_cannot_send_a_previous_report(self):
        self.invoke(self.wrapper, "--date", self.date)
        self.sent.unlink()
        with (self.runtime / "yeying-deployer.lock").open("a") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            proc = self.invoke(self.wrapper, "--date", self.date, expected=2)
            self.assertIn("holds lock", proc.stderr)
        self.invoke(self.wrapper, "--module", "../unlisted", "--date", self.date, expected=2)
        self.assertFalse(self.sent.exists())

    def test_partial_coverage_and_notification_failure_preserve_status(self):
        log = self.folder / "deploy/chat/logs/error.log"
        log.unlink()
        log.symlink_to(self.path)
        self.assertEqual(self.cli_result("doctor", expected=2)["sources"]["chat"], "invalid_log_path")
        self.env["NOTIFY_EXIT"] = "3"
        output = json.loads(self.invoke(self.wrapper, "--date", self.date, expected=1).stdout)
        self.assertEqual(output["analysis"]["status_counts"], {"success": 1, "invalid_log_path": 1})
        self.assertEqual(output["notification"], "failed")
        report = self.summary.with_suffix(".md").read_text()
        self.assertIn("覆盖不完整", report)
        self.assertIn("| chat | invalid_log_path | 未核实 |", report)
        self.assertIn("未覆盖：chat", json.loads(self.sent.read_text())[-1])
        output = json.loads(self.invoke(self.wrapper, "--date", self.date, "--module", "router").stdout)
        self.assertEqual(output["exit_code"], 0)
        self.assertEqual(output["notification"], "failed")

    def test_project_retry_and_required_mode(self):
        self.config["project"].update(enabled=True, client="missing.py")
        self.save()
        output = json.loads(self.invoke(self.wrapper, "--date", self.date).stdout)
        self.assertTrue(output["project"]["pending_retry"])
        self.assertIn("待重试", json.loads(self.sent.read_text())[-1])
        self.config["project"]["required"] = True
        self.save()
        self.invoke(self.wrapper, "--date", self.date, expected=2)
        self.assertIn("退出码：2", json.loads(self.sent.read_text())[-1])

    def test_model_failure_does_not_expose_diagnostics(self):
        self.env["MODEL_FAIL"] = "1"
        self.invoke(self.wrapper, "--date", self.date, expected=1)
        self.assertNotIn("private-model-diagnostic", self.summary.read_text() + self.sent.read_text())

    def test_notifier_times_out_without_changing_exit_code(self):
        import deployer_workflow
        self.addCleanup(os.umask, os.umask(0o077))
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.object(notify, "send", side_effect=subprocess.TimeoutExpired("notify", 20)), \
                mock.patch("builtins.print"):
            self.assertEqual(deployer_workflow.main(["scheduled", "--date", "2026-10-20", "--config", str(self.path)]), 0)
        self.assertEqual(self.cli_result("status")["notification"], "failed")

    def test_no_errors_still_reports_each_readable_module(self):
        self.invoke(self.wrapper, "--date", "2026-10-20")
        report = (self.runtime / "results/2026-10-20/summary.md").read_text()
        self.assertIn("| chat | ready | 0 |", report)
        self.assertIn("| router | ready | 0 |", report)
        self.assertIn("2/2", report)

if __name__ == "__main__":
    unittest.main()
