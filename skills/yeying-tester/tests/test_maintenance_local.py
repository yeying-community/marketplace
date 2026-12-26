import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import maintenance
import maintenance_local as local
from maintenance_evidence import Collector, select_work
from maintenance_notify import render_report


class LocalGateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.config = {
            "schema_version": 1, "state_dir": "state", "tester_config": "api.json",
            "test_lock_file": "test.lock", "source_repositories": {"tester": "tester", "book": "book"},
            "local_source": dict(tester_home="deployed", node_home="node", source_root="code",
                                 runtime="runtime", env_file="private.env"),
            "projects": {"book": {"checks": [{"kind": "e2e", "runner": "local-source"}]}},
        }
        maintenance.private_json(self.root / "api.json", {"url": "https://tester.example.test", "token": "example-test-token"})

    def load(self):
        maintenance.private_json(self.root / "config.json", self.config)
        return maintenance.load_config(self.root / "config.json")

    def test_runner_fixes_the_argv_and_result_inside_the_workspace(self):
        cfg = self.load()
        check = cfg["projects"]["book"]["checks"][0]
        self.assertEqual(check["result_file"], "output/book.json")
        self.assertEqual(check["repository"], "tester")
        self.assertEqual(check["argv"][-1], "book")
        self.assertEqual(cfg["local_source"]["tester_home"], str(self.root / "deployed"))
        for field in ("argv", "result_file", "project", "repository"):
            with self.subTest(field=field):
                self.config["projects"]["book"]["checks"][0][field] = "override"
                with self.assertRaises(ValueError):
                    self.load()
                self.config["projects"]["book"]["checks"][0].pop(field)
        self.config.pop("test_lock_file")
        with self.assertRaisesRegex(ValueError, "lock"):
            self.load()

    def test_deployed_services_cannot_pass_for_unexecuted_patches(self):
        local.validate_scope("node", {"tester": ["products/node/tests/flow.spec.ts"]})
        local.validate_scope("book", {"book": ["reader/index.md"]})
        for change in ({"node": ["src/server.ts"]}, {"tester": ["scripts/local-source-services.py"]},
                       {"tester": ["products/wallet/tests/login.spec.ts"]}, {"tester": ["docs/test-cases/chat.md"]}):
            with self.assertRaises(ValueError):
                local.validate_scope("node", change)

    def test_sandbox_sees_packaged_runtime_but_no_deployment_home_or_host_socket(self):
        cfg = self.load()
        with patch("maintenance_sandbox.shutil.which", return_value="/usr/bin/bwrap"):
            argv = local.candidate_command(cfg["local_source"], self.root, self.root / "empty", ["tester", "book"],
                                           "book", self.root / "fixture")
        self.assertIn("/browsers", argv)
        self.assertIn("/workspace/repositories/tester/manual", argv)
        self.assertNotIn(str(self.root / "deployed"), argv)
        self.assertNotIn("/var/run/docker.sock", argv)
        self.assertNotIn(str(self.root / "private.env"), argv)
        self.assertNotIn(str(self.root / "api.json"), argv)
        self.assertIn("--clearenv", argv)
        self.assertIn("--cap-drop", argv)

    def test_only_loopback_and_ephemeral_settings_are_forwarded(self):
        path = self.root / "exports"
        path.write_text("export WAREHOUSE_USER='name with spaces'\nexport WAREHOUSE_BASE_URL=http://localhost:1000\n"
                        "export ROUTER_RESPONSES_E2E_DB_PASSWORD=private\nexport TESTER_ENV_FILE=/root/.env\n"
                        "export ROUTER_PERSONAL_UPSTREAM_BASE_URL=https://provider.example\n")
        self.assertEqual(local.fixture_environment(path), {"WAREHOUSE_USER": "name with spaces",
                                                           "WAREHOUSE_BASE_URL": "http://localhost:1000"})
        path.write_text("export WAREHOUSE_USER=x ; do_something\n")
        with self.assertRaises(ValueError):
            local.fixture_environment(path)

    def test_a_different_service_revision_fails_and_is_cleaned_up(self):
        cfg = self.load()
        fixture = self.root / "fixture-node"

        def launch(argv, *args, **kwargs):
            if "start" in argv:
                (fixture / "state.json").write_text("{}")
                (fixture / "env.sh").write_text("")
                (fixture / "manifest.json").write_text(json.dumps({"source_commits": {"node": "b" * 40}}))

        commits = {"tester": {}, "node": {"community_head": "a" * 40}}
        with patch.object(local, "run_logged", side_effect=launch) as command:
            with self.assertRaisesRegex(ValueError, "revisions differ"):
                with local.services(cfg["local_source"], "node", commits, self.root, lambda: 120):
                    self.fail("must not start tests")
            self.assertIn("stop", command.call_args.args[0])
        self.assertFalse((fixture / "env.sh").exists())

    def test_new_preflight_is_attributed_once_while_retaining_older_case_evidence(self):
        cfg = self.load()
        cfg["private_report_root"] = str(self.root)
        cfg["projects"]["warehouse"] = {}
        cfg["limits"]["failure_projects_per_run"] = 3
        run = "2026-12-26_01-00-00+0800"
        older = "2026-12-25_01-00-00+0800"
        (self.root / run).mkdir()
        (self.root / run / "test.log").write_text(
            "sensitive-value\nLocal-source service manager failed: service exited; see /private/logs/warehouse-api.log\n")
        latest = dict(scope="__full__", run=run, stage="preflight-services", cases=[], counts=None)
        executed = dict(scope="__full__", run=older, stage="published", cases=[{"case_ids": []}], counts={"unexpected": 1})

        def api(path, query=None):
            if path == "overview":
                return {"projects": {"book": {}, "warehouse": {}}}
            if path.endswith("/runs"):
                return {"runs": [latest, executed]}
            if path.endswith("/failures"):
                self.assertIn("2026-12-25", path)
                return {"available": True, "items": [{"message": path.split("/")[1]}]}
            if "/runs/" in path:
                return latest if "2026-12-26" in path else executed
            return {}

        packet = Collector(cfg, api).collect()
        self.assertNotIn("sensitive-value", json.dumps(packet))
        self.assertEqual(packet["projects"]["book"]["failures"]["run"], older)
        tasks = select_work(packet, {}, cfg)
        self.assertEqual([t["project"] for t in tasks if t["kind"] == "failure"], ["warehouse"])
        self.assertEqual(tasks[0]["evidence"]["preflight_service"], "warehouse-api")

    def test_only_installed_unchanged_node_privileged_tests_can_run_on_host(self):
        release, candidate = self.root / "release", self.root / "candidate"
        for root in (release, candidate):
            (root / "products/node/tests").mkdir(parents=True)
            for file in ("playwright.config.ts", "playwright.safe.config.ts", "products/node/tests/api.spec.ts",
                         "products/node/fixtures.ts", "products/node/tests/notification-delivery.spec.ts"):
                (root / file).write_text("original")
        (candidate / "products/node/tests/new.spec.ts").write_text("new test")
        local.node_sources_match(release, candidate)
        for file in ("products/node/fixtures.ts", "products/node/tests/api.spec.ts"):
            (candidate / file).write_text("modified")
            with self.assertRaisesRegex(ValueError, "differ"):
                local.node_sources_match(release, candidate)
            (candidate / file).write_text("original")
        self.config["local_source"]["trusted_node_checks"] = "true"
        with self.assertRaisesRegex(ValueError, "boolean"):
            self.load()

    def test_trusted_node_invokes_installed_browser_isolation(self):
        cfg = self.load()
        def run(args, cwd, log, timeout, env):
            self.assertEqual(args[:3], ["bash", "scripts/browser-runtime.sh", "node"])
            self.assertEqual(cwd, self.root / "deployed")
            self.assertEqual(args[-1], "|".join(local.NODE_HOST_CASES))
            maintenance.private_json(Path(env["TESTER_ANALYSIS_RESULTS_FILE"]),
                                     {"cases": [{"case_ids": [key]} for key in local.NODE_HOST_CASES]})
        fixture = dict(NODE_API_URL="http://127.0.0.1:8200", NODE_TEST_DATABASE="tester_node_e2e_" + "b" * 16)
        with patch.object(local, "node_sources_match"), patch.object(local, "run_logged", side_effect=run):
            self.assertTrue(local.trusted_node_checks(cfg["local_source"], self.root, self.root, fixture, 300).is_file())

    def test_verification_error_exposes_only_case_numbers(self):
        path = self.root / "result"
        maintenance.private_json(path, {"cases": [{"case_ids": ["PJ-050", "private URL"], "outcome": "unexpected"},
                                                 {"case_ids": ["PJ-051"], "outcome": "expected"}]})
        self.assertEqual(local.failure_cases(path), " 1 of 2 cases need attention. PJ-050")
        path.write_text("invalid")
        self.assertEqual(local.failure_cases(path), "")

    def test_node_both_parts_must_pass_with_no_duplicates_or_skips(self):
        def case(key):
            return {"id": key, "project": "node", "case_ids": [key], "file": "products/node/tests/api.spec.ts",
                    "expected_status": "passed", "outcome": "expected", "attempts": [{"retry": 0, "status": "passed"}]}
        trusted = self.root / "host.json"
        sandbox = self.root / "sandbox.json"
        baseline = {"cases": [case(key) for key in (*local.NODE_HOST_CASES, "ND-API-001")]}
        maintenance.private_json(sandbox, {"status": "passed", "cases": [case("ND-API-001")]})
        host = {"status": "passed", "cases": [case(key) for key in local.NODE_HOST_CASES]}
        maintenance.private_json(trusted, host)
        result = maintenance.check_e2e_result(sandbox, "node", 0, baseline, self.root, trusted)
        self.assertEqual(result["passed"], 4)
        for bad in (case("ND-API-001"), dict(case("ND-API-004"), outcome="skipped")):
            host["cases"][0] = bad
            maintenance.private_json(trusted, host)
            with self.assertRaises(ValueError):
                maintenance.check_e2e_result(sandbox, "node", 0, baseline, self.root, trusted)

    def test_unresolved_findings_stay_blocked(self):
        result = dict(status="no_change", classification="unresolved", summary="unknown", root_cause="unknown",
                      evidence=[], coverage_findings=[], proposed_changes=[], limitations=[])
        cfg = self.load()
        with patch.object(maintenance, "prepare_repositories", return_value={}), \
                patch.object(maintenance, "run_agent", return_value=(result, {})):
            outcome = maintenance.process_task(cfg, {"project": "book", "kind": "failure"}, self.root, lambda: 600)
        self.assertEqual(outcome["status"], "blocked")

    def test_report_distinguishes_old_results_blockers_partial_pr_and_real_merge(self):
        url = "https://github.com/community/tester/pull/12"
        state = {}
        item = {"project": "book", "status": "blocked", "reason": "other repository failed",
                "delivery": {"repositories": {"tester": {"pr": url, "commit": "a" * 40}}}}
        maintenance.track_delivery(state, item)
        cfg = {"delivery": {"enabled": True}, "fork_owner": "contributor"}
        data = {"base": {"repo": {"full_name": "community/tester"}, "ref": "main"},
                "head": {"repo": {"full_name": "contributor/tester"}, "ref": "main", "sha": "b" * 40},
                "number": 12, "state": "closed", "merged_at": "2026-12-27T01:00:00Z"}
        with patch("maintenance.github_read", return_value=data):
            self.assertEqual(maintenance.refresh_pull_requests(cfg, state, lambda: 100)[0]["status"], "head_changed")
            data["head"]["sha"] = "a" * 40
            updates = maintenance.refresh_pull_requests(cfg, state, lambda: 100)
            self.assertEqual(updates[0]["status"], "merged")
            self.assertEqual(maintenance.refresh_pull_requests(cfg, state, lambda: 100), [])
        text = render_report({"items": [item], "projects": {"book": {"counts": {"expected": 35},
                              "run": "today", "stage": "preflight-services", "executed_run": "yesterday"}}}, 2)
        for value in ("35/35", "yesterday", "today", "other repository failed", url):
            self.assertIn(value, text)
        self.assertIn("已合并", render_report({"pull_requests": updates}, 0))


if __name__ == "__main__":
    unittest.main()
