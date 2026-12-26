import copy
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import maintenance
from maintenance import Busy, check_e2e_result, inspect_changes, load_config, lock_file, private_json, read_private, validate_result
from maintenance_sandbox import AgentFailure, ProcessFailure, agent_failure, prepare_agent_home, run_logged, sandbox_command


def result(**updates):
    return {"status": "analyzed", "classification": "test", "summary": "A source-backed finding",
            "root_cause": "A stale assertion", "evidence": ["case N-API-001, run R, source.ts:1"],
            "coverage_findings": [], "proposed_changes": ["Correct the contract assertion"], "limitations": [], **updates}


def executed_case(**updates):
    return {"id": "unique-case", "project": "node", "file": "products/node/tests/api.spec.ts", "case_ids": ["N-API-001"],
            "expected_status": "passed", "outcome": "expected", "attempts": [{"retry": 0, "status": "passed"}], **updates}


class TemporaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()


class ConfigurationTests(TemporaryTests):
    def setUp(self):
        super().setUp()
        private_json(self.root / "tester.json", {"url": "https://tester.example.test", "token": "fixture-token-value"})
        self.config_file = self.root / "maintenance.json"
        self.config = {"schema_version": 1, "tester_config": "tester.json", "state_dir": "state",
                       "source_repositories": {"tester": "sources/tester", "node": "sources/node"},
                       "projects": {"node": {"repositories": ["tester", "node"], "checks": []}}}

    def load(self):
        private_json(self.config_file, self.config)
        return load_config(self.config_file)

    def test_defaults_are_analysis_and_publication_is_not_enabled(self):
        config = self.load()
        self.assertEqual(config["mode"], "analyze")
        self.assertFalse(config["delivery"].get("enabled", False))
        self.assertFalse(config["notifications"]["enabled"])
        self.assertEqual(config["state_dir"], str(self.root / "state"))
        self.assertEqual(config["limits"]["failure_projects_per_run"], 1)

    def test_enabled_feishu_notifications_require_a_private_webhook_file(self):
        self.config["notifications"] = {"enabled": True, "feishu_config": "feishu.env", "deployer_common": "common.sh"}
        with self.assertRaises(ValueError):
            self.load()
        webhook = self.root / "feishu.env"
        webhook.write_text("TESTER_FEISHU_WEBHOOK_URL=https://open.feishu.cn/open-apis/bot/v2/hook/fixture\n")
        webhook.chmod(0o600)
        common = self.root / "common.sh"
        common.write_text("# shared notify entrypoint\n")
        self.assertEqual(self.load()["notifications"]["feishu_config"], str(webhook))
        self.assertEqual(self.load()["notifications"]["deployer_common"], str(common))

    def test_enabled_feishu_notifications_reject_insecure_or_symlinked_files(self):
        webhook = self.root / "feishu.env"
        webhook.write_text("TESTER_FEISHU_WEBHOOK_URL=https://open.feishu.cn/open-apis/bot/v2/hook/fixture\n")
        webhook.chmod(0o644)
        common = self.root / "common.sh"
        common.write_text("# shared notify entrypoint\n")
        self.config["notifications"] = {"enabled": True, "feishu_config": str(webhook), "deployer_common": str(common)}
        with self.assertRaises(ValueError):
            self.load()
        webhook.chmod(0o600)
        link = self.root / "feishu-link.env"
        link.symlink_to(webhook)
        self.config["notifications"]["feishu_config"] = str(link)
        with self.assertRaises(ValueError):
            self.load()

    def test_default_configuration_uses_the_yeying_tester_directory(self):
        self.assertEqual(maintenance.DEFAULT_CONFIG, Path.home() / ".config/yeying/tester/maintenance.json")

    def test_model_provider_url_can_come_from_auth_file(self):
        auth = self.root / "auth.json"
        private_json(auth, {"OPENAI_API_KEY": "opaque-fixture-key-value", "url": "https://relay.example.test/v1"})
        self.config["agent"] = {"auth_file": str(auth)}
        self.assertEqual(self.load()["agent"]["provider_url"], "https://relay.example.test/v1")

    def test_explicit_model_provider_url_overrides_auth_file_url(self):
        auth = self.root / "auth.json"
        private_json(auth, {"OPENAI_API_KEY": "opaque-fixture-key-value", "url": "https://relay.example.test/v1"})
        self.config["agent"] = {"auth_file": str(auth), "provider_url": "https://other.example.test/v1"}
        self.assertEqual(self.load()["agent"]["provider_url"], "https://other.example.test/v1")

    def test_unknown_or_removed_fields_fail_visibly(self):
        self.config["cron"] = "* * * * *"
        with self.assertRaises(ValueError):
            self.load()

    def test_secret_file_permissions_are_checked(self):
        (self.root / "tester.json").chmod(0o644)
        with self.assertRaises(ValueError):
            self.load()

    def test_configuration_symlink_is_not_followed(self):
        private_json(self.root / "actual.json", self.config)
        self.config_file.symlink_to(self.root / "actual.json")
        with self.assertRaises(ValueError):
            load_config(self.config_file)

    def test_explicit_connection_does_not_use_ambient_token(self):
        with patch.dict(os.environ, {"YEYING_TESTER_URL": "https://wrong.example.test", "YEYING_TESTER_TOKEN": "wrong-token"}):
            config = self.load()
            self.assertEqual(maintenance.tester.connection_settings(config["tester_config"])[0], "https://tester.example.test")

    def test_e2e_verification_artifact_stays_outside_source(self):
        self.config["projects"]["node"]["checks"] = [{"repository": "tester", "argv": ["python3", "verify.py"],
                                                       "kind": "e2e", "result_file": "../escape.json"}]
        with self.assertRaises(ValueError):
            self.load()
        self.config["projects"]["node"]["checks"][0]["result_file"] = "output/node-execution.json"
        self.assertEqual(self.load()["projects"]["node"]["checks"][0]["kind"], "e2e")

    def test_repair_requires_a_fork_and_rejects_shell_command_strings(self):
        self.config["mode"] = "repair"
        with self.assertRaises(ValueError):
            self.load()
        self.config["fork_owner"] = "community-contributor"
        self.config["projects"]["node"]["checks"] = [{"repository": "tester", "argv": "python3 verify.py", "kind": "unit"}]
        with self.assertRaises(ValueError):
            self.load()

    def test_invalid_provider_urls_and_unbounded_limits_are_rejected(self):
        self.config["agent"] = {"provider_url": "http://user:secret@example.test/v1"}
        with self.assertRaises(ValueError):
            self.load()

    def test_dependencies_are_read_only_by_default(self):
        self.config["source_repositories"]["router"] = "sources/router"
        self.config["projects"]["node"]["repositories"].append("router")
        self.assertEqual(self.load()["projects"]["node"]["writable_repositories"], ["node", "tester"])

    def test_all_configured_paths_resolve_against_the_private_configuration(self):
        self.config["published_report_root"] = "reports"
        self.config["test_lock_file"] = "test.lock"
        value = self.load()
        self.assertEqual(value["published_report_root"], str(self.root / "reports"))
        self.assertEqual(value["test_lock_file"], str(self.root / "test.lock"))
        self.config["agent"] = {}
        self.config["limits"] = {"cycle_seconds": 86400}
        with self.assertRaises(ValueError):
            self.load()


class FilesystemTests(TemporaryTests):
    def test_state_writes_are_private_and_atomic(self):
        target = self.root / "state.json"
        private_json(target, {"value": 1})
        private_json(target, {"value": 2})
        self.assertEqual(read_private(target), {"value": 2})
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        self.assertEqual(list(self.root.glob(".maintenance-*")), [])

    def test_lock_prevents_overlapping_invocations(self):
        target = self.root / "lock"
        with lock_file(target):
            with self.assertRaises(Busy):
                with lock_file(target):
                    self.fail("Acquired an already-held lock")
        with lock_file(target):
            pass

    def test_only_a_requested_bounded_wait_retries_the_batch_lock(self):
        path = self.root / "batch.lock"
        with patch("maintenance.fcntl.flock", side_effect=[BlockingIOError(), None]) as acquire, \
                patch("maintenance.time.sleep") as sleep:
            with lock_file(path, wait_seconds=30):
                self.assertEqual(acquire.call_count, 2)
            sleep.assert_called_once_with(5)
        with lock_file(path):
            with self.assertRaises(Busy):
                with lock_file(path, wait_seconds=0.01):
                    self.fail("Acquired an already-held lock")

    def test_lock_does_not_follow_symlinks(self):
        original = self.root / "original"
        original.write_text("keep")
        target = self.root / "lock"
        target.symlink_to(original)
        with self.assertRaises(OSError):
            with lock_file(target):
                pass
        self.assertEqual(original.read_text(), "keep")

    def test_agent_home_contains_only_a_temporary_model_credential_and_minimal_config(self):
        auth = self.root / "auth.json"
        private_json(auth, {"OPENAI_API_KEY": "opaque-fixture-key-value", "url": "https://relay.example.test/v1"})
        home = self.root / "agent-home"
        prepare_agent_home({"auth_file": str(auth), "model": "configured-model", "provider_url": "https://relay.example.test/v1"}, home)
        self.assertEqual(set(path.name for path in home.iterdir()), {"auth.json", "config.toml"})
        self.assertNotIn("opaque-fixture-key-value", (home / "config.toml").read_text())
        self.assertNotIn('"url"', (home / "auth.json").read_text())
        self.assertIn("https://relay.example.test/v1", (home / "config.toml").read_text())
        self.assertEqual((home / "auth.json").stat().st_mode & 0o777, 0o600)

    def test_sandbox_excludes_host_home_and_deployment(self):
        workspace, home, command_root = self.root / "workspace", self.root / "home", self.root / "codex"
        for path in (workspace, home, command_root):
            path.mkdir()
        with patch("maintenance_sandbox.shutil.which", return_value="/usr/bin/bwrap"):
            command = sandbox_command({"command_root": str(command_root)}, workspace, home, ["tester"], ["python3", "test.py"], writable=True)
        self.assertIn("--unshare-all", command)
        self.assertIn("--clearenv", command)
        self.assertNotIn("/root", command)
        self.assertNotIn("/opt/deploy/tester", command)
        self.assertNotIn("/var/run/docker.sock", command)
        self.assertIn("/workspace/repositories/tester/.git", command)


class ResultTests(TemporaryTests):
    def test_unrelated_fork_work_blocks_only_a_publication_that_changes_that_repository(self):
        commits = {
            "chat": {"fork_has_unrelated": False},
            "tester": {"fork_has_unrelated": True},
            "router": {"fork_has_unrelated": False},
        }
        self.assertEqual(maintenance.pending_fork_repositories(commits, {"chat": ["src/app.ts"]}), [])
        self.assertEqual(maintenance.pending_fork_repositories(commits, {"tester": ["products/chat/tests/app.spec.ts"]}), ["tester"])
        self.assertEqual(maintenance.pending_fork_repositories(commits, {"chat": ["src/app.ts"], "tester": ["products/chat/tests/app.spec.ts"]}), ["tester"])

    def test_pending_fork_history_distinguishes_maintenance_commits_from_user_work(self):
        self.assertEqual(maintenance.classify_pending_fork_commits(""), (False, False))
        self.assertEqual(maintenance.classify_pending_fork_commits("test: fix case\n\n[tester-maintenance:abc]\x00"), (True, False))
        pending = "test: fix case\n\n[tester-maintenance:abc]\x00docs: update project\n"
        self.assertEqual(maintenance.classify_pending_fork_commits(pending), (True, True))

    def test_result_contract_is_validated_independently_of_the_model(self):
        self.assertEqual(validate_result(result())["classification"], "test")
        for value in ([], {"status": "changed"}, result(status="invented"), result(evidence="not-an-array"), result(status="changed", evidence=[])):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    validate_result(value)

    def write_e2e(self, **updates):
        path = self.root / "execution.json"
        value = {"status": "passed", "cases": [executed_case()], **updates}
        path.write_text(json.dumps(value))
        return path

    def test_e2e_result_needs_fresh_executed_expected_cases(self):
        path = self.write_e2e()
        self.assertEqual(check_e2e_result(path, "node", time.time() - 10)["passed"], 1)
        for outcome in ("skipped", "flaky", "expected-failure", "unexpected", "not-run"):
            path = self.write_e2e(cases=[executed_case(outcome=outcome)])
            with self.assertRaises(ValueError):
                check_e2e_result(path, "node", time.time() - 10)

    def test_e2e_result_cannot_use_stale_empty_or_other_project_output(self):
        path = self.write_e2e()
        with self.assertRaises(ValueError):
            check_e2e_result(path, "node", time.time() + 10)
        with self.assertRaises(ValueError):
            check_e2e_result(path, "wallet", time.time() - 10)
        path = self.write_e2e(cases=[])
        with self.assertRaises(ValueError):
            check_e2e_result(path, "node", time.time() - 10)

    def test_e2e_cannot_pass_by_removing_a_previously_observed_case(self):
        path = self.write_e2e(cases=[executed_case(case_ids=["N-API-002"])])
        baseline = {"cases": [{"case_ids": ["N-API-001"]}]}
        with self.assertRaises(ValueError):
            check_e2e_result(path, "node", time.time() - 10, baseline)

    def test_e2e_artifact_must_stay_beneath_private_output_even_through_symlink(self):
        output = self.root / "output"
        output.mkdir()
        outside = self.root / "outside"
        outside.write_text(json.dumps({"status": "passed", "cases": [executed_case()]}))
        (output / "nested").symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            check_e2e_result(output / "nested/outside", "node", time.time() - 10, output_root=output)
        with self.assertRaises(ValueError):
            check_e2e_result(outside, "node", time.time() - 10, output_root=output)

    def test_e2e_artifact_rejects_symlinked_output_root(self):
        actual = self.root / "actual-output"
        actual.mkdir()
        output = self.root / "output"
        output.symlink_to(actual, target_is_directory=True)
        path = actual / "node.json"
        path.write_text(json.dumps({"status": "passed", "cases": [executed_case()]}))
        with self.assertRaises(ValueError):
            check_e2e_result(path, "node", time.time() - 10, output_root=output)

    def test_malformed_e2e_data_is_rejected_as_invalid_evidence(self):
        for invalid in ([], {"cases": "not-an-array"}, {"cases": ["not-a-case"]}):
            path = self.root / "malformed.json"
            path.write_text(json.dumps(invalid))
            with self.assertRaises(ValueError):
                check_e2e_result(path, "node", time.time() - 10)

    def test_passing_label_without_an_execution_attempt_is_rejected(self):
        for fields in ({"attempts": []}, {"attempts": [{"status": "skipped", "retry": 0}]},
                       {"attempts": [{"status": "passed", "retry": 1}]}, {"file": "../private.spec.ts"},
                       {"expected_status": None}, {"id": ""}):
            path = self.write_e2e(cases=[executed_case(**fields)])
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                check_e2e_result(path, "node", time.time() - 10)

    def test_duplicates_cannot_replace_a_missing_source_scenario(self):
        path = self.write_e2e(cases=[executed_case(), executed_case(id="unique-case")])
        with self.assertRaises(ValueError):
            check_e2e_result(path, "node", time.time() - 10)
        path = self.write_e2e(cases=[executed_case(), executed_case(id="another-case")])
        baseline = {"cases": [executed_case(file="products/node/tests/other.spec.ts")]}
        with self.assertRaises(ValueError):
            check_e2e_result(path, "node", time.time() - 10, baseline)

    def test_verification_must_cover_product_dependencies_and_shared_runner_edits(self):
        config = {"projects": {"node": {}, "router": {}, "wallet": {}}}
        task = {"project": "router"}
        self.assertEqual(maintenance.affected_projects(config, task, {"node": ["src/server.ts"]}), {"router", "node"})
        self.assertEqual(maintenance.affected_projects(config, task, {"tester": ["shared/helpers.ts"]}), {"node", "router", "wallet"})
        self.assertEqual(maintenance.affected_projects(config, task, {"tester": ["products/router/tests/api.spec.ts"]}), {"router"})

    def test_verification_collects_checks_from_every_affected_project(self):
        config = {"projects": {
            "node": {"checks": [{"repository": "tester", "argv": ["node", "node.json"], "kind": "e2e"}]},
            "router": {"checks": [{"repository": "tester", "argv": ["node", "router.json"], "kind": "e2e"}]},
        }}
        required = maintenance.affected_projects(config, {"project": "router"}, {"node": ["src/server.ts"]})
        checks = []
        for project in sorted(required):
            for check in config["projects"][project]["checks"]:
                value = dict(check)
                value.setdefault("project", project)
                checks.append(value)
        self.assertEqual({check["project"] for check in checks}, {"node", "router"})

    def test_existing_pr_description_is_preserved_and_new_findings_are_appended_once(self):
        task = {"project": "node", "fingerprint": "fixture-fingerprint"}
        existing = {"title": "previous work", "body": "## Earlier Router repair\nKeep the original evidence.\n"}
        title, body = maintenance.publication_text(task, result(), [], existing, pending=True)
        self.assertIn(existing["body"].strip(), body)
        self.assertIn("A stale assertion", body)
        self.assertEqual(title, "test: maintain E2E regressions and user-journey coverage")
        self.assertEqual(maintenance.publication_text(task, result(), [], {"body": body})[1], body)


class PatchTests(TemporaryTests):
    def setUp(self):
        super().setUp()
        self.workspace = self.root / "workspace"
        self.repo = self.workspace / "repositories/tester"
        self.repo.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "--initial-branch=main", str(self.repo)], check=True)
        self.spec = self.repo / "products/node/tests/api.spec.ts"
        self.spec.parent.mkdir(parents=True)
        self.spec.write_text("test('N-API-001', async () => { expect(true).toBe(true) })\n")
        self.git("add", ".")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", "-c", "commit.gpgsign=false", "commit", "-qm", "baseline")
        self.commits = {"tester": {"head": self.git("rev-parse", "HEAD")}}
        self.config = {"limits": dict(maintenance.DEFAULT_LIMITS)}

    def git(self, *args):
        return subprocess.check_output(["git", "-c", "core.hooksPath=/dev/null", "-C", str(self.repo), *args], text=True).strip()

    def inspect(self):
        return inspect_changes(self.config, self.workspace, self.commits)

    def test_controller_commits_only_after_verification_and_records_the_remote_head(self):
        # Local Git with a stand-in for the external GitHub adapter. No network or credentials.
        import shutil
        wrapper = self.root / "github/scripts/github_delivery.py"
        wrapper.parent.mkdir(parents=True)
        wrapper.write_text(
            "import pathlib,subprocess,sys\n"
            "p=pathlib.Path(__file__).parent/'dry'\n"
            "if '--dry-run' in sys.argv: p.touch()\n"
            "else:\n"
            " assert p.is_file()\n"
            " subprocess.run(['git','update-ref','refs/remotes/origin/main','HEAD'],check=True)\n"
            " print('https://github.com/community/tester/pull/42')\n")
        auth = self.root / "empty.toml"
        auth.touch(mode=0o600)
        cfg = {**self.config, "mode": "repair", "agent": {}, "fork_owner": "member", "state_dir": str(self.root),
               "projects": {"node": {"writable_repositories": ["tester"], "checks": [
                   {"kind": "e2e", "runner": "local-source", "result_file": "output/node.json",
                    "repository": "tester", "argv": ["fixture"]}]}},
               "delivery": {"enabled": True, "github_config": str(auth), "github_skill": str(self.root / "github")}}
        task = {"project": "node", "kind": "failure", "fingerprint": "abc", "evidence": {}}
        self.commits["tester"]["upstream"] = "community/tester"

        def prepare(config, task, workspace):
            shutil.copytree(self.repo, workspace / "repositories/tester")
            return self.commits

        def agent(config, workspace, private, commits, phase, *args, **kwargs):
            if phase == "analysis":
                return result(), {}
            target = workspace / "repositories/tester/products/node/tests/api.spec.ts"
            target.write_text(target.read_text() + "// additional coverage\n")
            return result(status="changed"), {}

        def check(config, project, workspace, *args):
            self.assertFalse((wrapper.parent / "dry").exists())
            path = workspace / "output/node.json"
            private_json(path, {"status": "passed", "cases": [executed_case()]})
            # A same-tick fixture write on Linux may inherit the previous kernel clock tick.
            now = time.time_ns()
            os.utime(path, ns=(now, now))
            return {"exit_code": 0}

        with patch("maintenance.prepare_repositories", side_effect=prepare), \
                patch("maintenance.run_agent", side_effect=agent), patch("maintenance.configured_secrets", return_value=[]), \
                patch("maintenance_local.run_local", side_effect=check), patch("maintenance.existing_delivery_pr", return_value=None):
            outcome = maintenance.process_task(cfg, task, self.root, lambda: 900)
        directory = self.root / "node-failure"
        repo = directory / "workspace/repositories/tester"
        self.assertEqual(outcome["status"], "published")
        self.assertEqual(outcome["verification"][0]["passed"], 1)
        self.assertEqual(outcome["repositories"]["tester"]["commit"], maintenance.git(repo, "rev-parse", "origin/main"))
        self.assertEqual(read_private(directory / "delivery-receipt.json")["repositories"], outcome["repositories"])
        self.assertIn("[tester-maintenance:abc]", maintenance.git(repo, "log", "-1", "--format=%B"))

    def test_operator_patch_is_private_and_product_scoped(self):
        self.config["projects"] = {key: {"writable_repositories": ["tester"]} for key in ("book", "node")}
        self.spec.write_text(self.spec.read_text() + "// new scenario\n")
        diff = self.root / "case.patch"
        diff.write_text(self.git("diff") + "\n")
        self.git("restore", "--", str(self.spec))
        diff.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "private"):
            maintenance.apply_tester_patch(self.config, "node", self.workspace, self.commits, diff)
        diff.chmod(0o600)
        with patch.object(maintenance, "configured_secrets", return_value=()):
            with self.assertRaisesRegex(ValueError, "selected product"):
                maintenance.apply_tester_patch(self.config, "book", self.workspace, self.commits, diff)
            self.git("restore", "--staged", "--worktree", "--", str(self.spec))
            self.assertEqual(maintenance.apply_tester_patch(self.config, "node", self.workspace, self.commits, diff),
                             {"tester": ["products/node/tests/api.spec.ts"]})

    def test_legitimate_source_and_case_documentation_are_detected(self):
        self.spec.write_text(self.spec.read_text() + "// independent read verifies persisted user state\n")
        doc = self.repo / "docs/test-cases/node.md"
        doc.parent.mkdir(parents=True)
        doc.write_text("# N-API-001 coverage\n")
        self.assertEqual(self.inspect()["tester"], ["docs/test-cases/node.md", "products/node/tests/api.spec.ts"])

    def test_skip_expected_failure_exclusive_and_core_mock_are_rejected(self):
        for addition in ("test.skip(true)", "test.fail()", "test.only('x')", "route.fulfill({})", "page.waitForTimeout(1000)"):
            self.spec.write_text("test('N-API-001', async () => { expect(true).toBe(true) })\n" + addition)
            with self.subTest(addition=addition):
                with self.assertRaises(ValueError):
                    self.inspect()

    def test_runtime_credentials_and_control_paths_cannot_be_published(self):
        for name in (".env.local", "config.yaml", ".github/workflows/ci.yml"):
            target = self.repo / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("private runtime value")
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    self.inspect()
            target.unlink()

    def test_new_credential_shapes_and_symlinks_are_rejected(self):
        target = self.repo / "new.ts"
        target.write_text("const token = '" + "sk-" + "x" * 32 + "'")
        with self.assertRaises(ValueError):
            self.inspect()
        target.unlink()
        target.symlink_to(self.spec)
        with self.assertRaises(ValueError):
            self.inspect()

    def test_existing_fixture_key_does_not_block_unrelated_assertion_correction(self):
        self.spec.write_text(self.spec.read_text() + "const publicFixtureKey = '0x" + "1" * 64 + "'\n")
        self.git("add", ".")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", "-c", "commit.gpgsign=false", "commit", "-qm", "fixture")
        self.commits["tester"]["head"] = self.git("rev-parse", "HEAD")
        self.spec.write_text(self.spec.read_text() + "// verify final persisted user state\n")
        self.assertIn("tester", self.inspect())

    def test_test_file_deletion_and_oversized_patch_are_rejected(self):
        original = self.spec.read_text()
        self.spec.unlink()
        with self.assertRaises(ValueError):
            self.inspect()
        self.spec.write_text(original + "x" * 1000)
        self.config["limits"]["max_patch_bytes"] = 100
        with self.assertRaises(ValueError):
            self.inspect()

    def test_verification_discards_ignored_artifacts_and_keeps_reviewed_new_source(self):
        (self.repo / ".gitignore").write_text("generated/\n")
        self.git("add", ".gitignore")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", "-c", "commit.gpgsign=false", "commit", "-qm", "ignore builds")
        self.commits["tester"]["head"] = self.git("rev-parse", "HEAD")
        generated = self.repo / "generated/fake-run.json"
        generated.parent.mkdir()
        generated.write_text("model-created execution")
        new_source = self.repo / "products/node/tests/new.spec.ts"
        new_source.write_text("// additional real service regression\n")
        (self.workspace / "output").mkdir()
        (self.workspace / "output/fake-execution.json").write_text("not verification")
        changes = self.inspect()
        maintenance.prepare_verification(self.workspace, changes, self.commits)
        self.assertFalse(generated.exists())
        self.assertTrue(new_source.exists())
        self.assertEqual(list((self.workspace / "output").iterdir()), [])
        self.assertEqual(self.inspect(), changes)


class ProcessTests(TemporaryTests):
    def test_git_failure_keeps_diagnostics_private_and_out_of_summary(self):
        log = self.root / "private/git.log"
        token = maintenance.GIT_DIAGNOSTICS.set(log)
        try:
            with self.assertRaises(ProcessFailure) as caught:
                maintenance.git(self.root, "fixture-unknown-command")
        finally:
            maintenance.GIT_DIAGNOSTICS.reset(token)
        self.assertIn("Git fixture-unknown-command failed", str(caught.exception))
        self.assertNotIn("not a git command", str(caught.exception))
        self.assertIn("not a git command", log.read_text())
        self.assertEqual(log.stat().st_mode & 0o777, 0o600)

    def test_git_diagnostics_are_bounded_and_reject_symlinks(self):
        log = self.root / "git.log"
        token = maintenance.GIT_DIAGNOSTICS.set(log)
        try:
            for _ in range(30):
                maintenance.git_diagnostic(["git", "fetch"], "x" * 100000, "y" * 100000, 128)
            self.assertLessEqual(log.stat().st_size, 1024 * 1024)
            log.unlink()
            actual = self.root / "actual"
            actual.write_text("keep")
            log.symlink_to(actual)
            with self.assertRaises(OSError):
                maintenance.git_diagnostic(["git"], "", "", 128)
            self.assertEqual(actual.read_text(), "keep")
        finally:
            maintenance.GIT_DIAGNOSTICS.reset(token)

    def test_provider_errors_are_actionable_without_echoing_private_log_content(self):
        log = self.root / "analysis.log"
        log.write_text('403 Forbidden 当前账号对模型 gpt-5.6 没有有效权益 credential=never-copy-this')
        failure = agent_failure(ProcessFailure("Process returned exit code 1.", 1), log)
        self.assertIsInstance(failure, AgentFailure)
        self.assertEqual(failure.code, "model-entitlement")
        self.assertNotIn("never-copy-this", str(failure))

    def test_provider_quota_messages_in_chinese_are_classified_as_entitlement(self):
        log = self.root / "analysis-quota.log"
        log.write_text("403 Forbidden API Token 消费限额已用尽 credential=never-copy-this")
        failure = agent_failure(ProcessFailure("Process returned exit code 1.", 1), log)
        self.assertIsInstance(failure, AgentFailure)
        self.assertEqual(failure.code, "model-entitlement")
        self.assertNotIn("never-copy-this", str(failure))

    def test_git_preparation_consumes_the_remaining_cycle_budget(self):
        token = maintenance.CYCLE_DEADLINE.set(time.monotonic() - 1)
        try:
            with self.assertRaises(ProcessFailure), patch("maintenance.subprocess.Popen") as process:
                maintenance.git(self.root, "status")
            process.assert_not_called()
        finally:
            maintenance.CYCLE_DEADLINE.reset(token)

    def test_timeout_is_bounded_and_log_is_private(self):
        log = self.root / "process.log"
        started = time.monotonic()
        with self.assertRaises(ProcessFailure):
            run_logged([sys.executable, "-c", "import time;time.sleep(30)"], self.root, log, 0.15)
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(log.stat().st_mode & 0o777, 0o600)

    def test_exit_status_and_log_budget_cannot_be_reported_as_success(self):
        with self.assertRaises(ProcessFailure) as error:
            run_logged([sys.executable, "-c", "raise SystemExit(7)"], self.root, self.root / "exit.log", 5)
        self.assertEqual(error.exception.returncode, 7)
        with self.assertRaises(ProcessFailure):
            run_logged([sys.executable, "-c", "print('x'*10000)"], self.root, self.root / "big.log", 5, max_log_bytes=100)


class RepositoryPreparationTests(TemporaryTests):
    def test_unrelated_pending_fork_does_not_block_read_only_or_unmodified_repository_preparation(self):
        sources = {name: self.root / "sources" / name for name in ("chat", "tester")}
        urls = {name: f"https://github.com/yeying-community/{name}.git" for name in sources}
        upstream_heads = {name: ("a" if name == "chat" else "c") * 40 for name in sources}
        fork_head = "b" * 40
        config = {
            "mode": "repair",
            "fork_owner": "liuppx",
            "delivery": {},
            "projects": {"chat": {"repositories": ["chat", "tester"], "writable_repositories": ["chat", "tester"]}},
            "source_repositories": {name: str(path) for name, path in sources.items()},
        }
        calls = []
        fetched = {}
        fetch_calls = []

        def fetch(repo, remote, remote_url):
            fetched[repo] = remote
            fetch_calls.append((repo.name, remote))
            return remote_url

        def command(repo, *arguments, **kwargs):
            calls.append((repo, *arguments))
            name = repo.name
            if arguments == ("remote",):
                return "origin\nupstream"
            if arguments == ("remote", "get-url", "upstream"):
                return urls[name]
            if arguments == ("rev-parse", "FETCH_HEAD"):
                return fork_head if fetched.get(repo) == "origin" else upstream_heads[name]
            if name == "tester" and arguments == ("log", "--format=%B%x00", f"{upstream_heads['tester']}..{fork_head}"):
                return "test(project): correlate audit failures\n\n[unrelated-user-work]\x00"
            if arguments == ("rev-parse", f"{upstream_heads[name]}^{{tree}}"):
                return ("d" if name == "tester" else "e") * 40
            if arguments == ("rev-parse", f"{fork_head}^{{tree}}"):
                return "f" * 40
            if arguments == ("rev-parse", "HEAD^{tree}"):
                return ("d" if name == "tester" else "e") * 40
            if arguments == ("rev-parse", "upstream/main"):
                return upstream_heads[name]
            return ""

        with patch("maintenance.git", side_effect=command), patch("maintenance.fetch_github_main", side_effect=fetch):
            receipt = maintenance.prepare_repositories(config, {"project": "chat", "fingerprint": "task"}, self.root / "workspace")

        self.assertEqual(receipt["tester"]["head"], upstream_heads["tester"])
        self.assertTrue(receipt["tester"]["fork_has_unrelated"])
        self.assertFalse(receipt["tester"]["pending_maintenance"])
        self.assertEqual(receipt["chat"]["head"], upstream_heads["chat"])
        self.assertFalse(receipt["chat"]["fork_has_unrelated"])
        self.assertEqual(fetch_calls, [("chat", "upstream"), ("chat", "origin"), ("tester", "upstream"), ("tester", "origin")])

    def test_successful_ssh_transport_is_preserved(self):
        url = "git@github.com:yeying-community/node.git"
        with patch("maintenance.git", return_value="") as command:
            self.assertEqual(maintenance.fetch_github_main(self.root, "upstream", url), url)
        command.assert_called_once_with(self.root, "fetch", "--no-tags", "upstream", "main")

    def test_failed_https_has_one_ssh_attempt_for_the_same_repository(self):
        url = "https://github.com/yeying-community/node.git"
        with patch("maintenance.git", side_effect=[ProcessFailure("fetch failed", 128), "", ""]) as command:
            actual = maintenance.fetch_github_main(self.root, "upstream", url)
        self.assertEqual(actual, "git@github.com:yeying-community/node.git")
        self.assertEqual(command.call_count, 3)
        self.assertEqual(command.call_args_list[1].args,
                         (self.root, "remote", "set-url", "upstream", actual))

    def test_failed_ssh_has_one_https_attempt_without_a_retry_loop(self):
        url = "ssh://git@github.com/yeying-community/node.git"
        with patch("maintenance.git", side_effect=[ProcessFailure("fetch failed", 128), "", ProcessFailure("failed", 128)]) as command:
            with self.assertRaises(ProcessFailure):
                maintenance.fetch_github_main(self.root, "upstream", url)
        self.assertEqual(command.call_count, 3)
        self.assertEqual(command.call_args_list[1].args[-1], "https://github.com/yeying-community/node.git")

    def test_timeout_does_not_start_a_second_transport(self):
        with patch("maintenance.git", side_effect=ProcessFailure("time budget exhausted")) as command:
            with self.assertRaises(ProcessFailure):
                maintenance.fetch_github_main(self.root, "upstream", "git@github.com:community/node.git")
        self.assertEqual(command.call_count, 1)

    def test_credentials_and_non_github_hosts_are_rejected_before_fetch(self):
        for url in ("https://secret@github.com/community/node.git", "git@other.example:community/node.git"):
            with self.subTest(url=url), patch("maintenance.git") as command:
                with self.assertRaises(ValueError):
                    maintenance.fetch_github_main(self.root, "upstream", url)
                command.assert_not_called()

    def test_repository_clones_keep_the_source_transport_and_source_untouched(self):
        source = self.root / "original"
        url = "git@github.com:yeying-community/node.git"
        config = {"mode": "analyze", "projects": {"node": {"repositories": ["node"]}},
                  "source_repositories": {"node": str(source)}}
        calls = []

        def command(repo, *arguments, **kwargs):
            calls.append((repo, *arguments))
            if arguments == ("remote",):
                return "origin\nupstream"
            if arguments == ("remote", "get-url", "upstream"):
                return url
            if arguments and arguments[0] == "rev-parse":
                return "a" * 40
            return ""

        with patch("maintenance.git", side_effect=command), patch("maintenance.fetch_github_main", return_value=url) as fetch:
            receipt = maintenance.prepare_repositories(config, {"project": "node"}, self.root / "workspace")
        destination = self.root / "workspace/repositories/node"
        self.assertIn((destination, "remote", "add", "upstream", url), calls)
        fetch.assert_called_once_with(destination, "upstream", url)
        source_calls = [call[1] for call in calls if call[0] == source]
        self.assertEqual(source_calls, ["remote", "remote", "clone"])
        self.assertEqual(receipt["node"]["fetch_transport"], "ssh")


class ControllerTests(TemporaryTests):
    def setUp(self):
        super().setUp()
        private_json(self.root / "tester.json", {"url": "https://tester.example.test", "token": "private-fixture-token"})
        self.config = {"state_dir": str(self.root / "state"), "tester_config": str(self.root / "tester.json"),
                       "mode": "analyze", "agent": {}, "limits": dict(maintenance.DEFAULT_LIMITS), "projects": {"node": {}}}
        self.task = {"project": "node", "kind": "failure", "fingerprint": "fingerprint", "evidence": {}}

    def test_a_failed_batch_is_not_resolved_by_an_empty_repair_or_pending_pr(self):
        self.config["mode"] = "repair"
        self.config["projects"]["node"]["writable_repositories"] = ["tester"]
        finding = {**result(), "status": "analyzed", "classification": "test"}
        pending = {**finding, "status": "no_change", "summary": "Pending PR and rerun."}
        with patch("maintenance.prepare_repositories", return_value={}), \
                patch("maintenance.run_agent", side_effect=[(finding, {}), (pending, {})]):
            outcome = maintenance.process_task(self.config, self.task, self.root, lambda: 900)
        self.assertEqual(outcome["status"], "blocked")
        self.assertEqual(read_private(self.root / "node-failure/workspace/analysis.json"), finding)

    def test_busy_test_queue_captures_evidence_without_running_a_model(self):
        packet = {"overview": {"queue": {"active": {"id": "test-batch"}, "queued": 0}}}
        with patch("maintenance.Collector") as collector, patch("maintenance.select_work", return_value=[self.task]), patch("maintenance.process_task") as process:
            collector.return_value.collect.return_value = packet
            value = maintenance.run_cycle(self.config)
        self.assertEqual(value["status"], "deferred")
        process.assert_not_called()
        self.assertTrue((self.root / "state/runs" / value["run"] / "evidence.json").is_file())

    def test_model_entitlement_failure_defers_remaining_work_and_records_a_private_receipt(self):
        packet = {"overview": {"queue": {}}}
        with patch("maintenance.Collector") as collector, patch("maintenance.select_work", return_value=[self.task, self.task]), patch("maintenance.process_task", side_effect=AgentFailure("model-entitlement", "Model quota unavailable")) as process:
            collector.return_value.collect.return_value = packet
            value = maintenance.run_cycle(self.config)
        self.assertEqual(process.call_count, 1)
        self.assertEqual(value["status"], "needs-attention")
        self.assertEqual(value["items"][0]["error_code"], "model-entitlement")
        self.assertEqual(read_private(self.root / "state/latest.json")["run"], value["run"])
        self.assertIn("fingerprint", read_private(self.root / "state/state.json")["work"])

    def test_collection_never_changes_cooldown_state_or_invokes_a_model(self):
        with patch("maintenance.Collector") as collector, patch("maintenance.select_work", return_value=[self.task]), patch("maintenance.process_task") as process:
            collector.return_value.collect.return_value = {"overview": {}}
            value = maintenance.run_cycle(self.config, collect_only=True)
        self.assertEqual(value["status"], "collected")
        self.assertFalse((self.root / "state/state.json").exists())
        process.assert_not_called()


if __name__ == "__main__":
    unittest.main()
