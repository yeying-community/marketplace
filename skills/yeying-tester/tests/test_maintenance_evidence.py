import copy
import csv
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from maintenance import DEFAULT_LIMITS
from maintenance_evidence import Collector, attention, coverage_observations, local_published_failures, sanitize, select_work


RUN = "2026-12-19_03-00-00+0800"


def record(project="node", *, stage="published", outcome="unexpected", scope=None, cases=True):
    return {"project": project, "run": RUN, "scope": scope or project, "mode": "local-source", "stage": stage,
            "counts": {outcome: 1} if cases else None, "config": {"tester_commit": "a" * 40, "source_commits": {project: "b" * 40}},
            "cases": [{"id": "stable-test-id", "case_ids": ["N-API-001"], "file": "products/node/tests/api.spec.ts",
                       "outcome": outcome}] if cases else []}


def packet(*names):
    return {"overview": {"queue": {"active": None, "queued": 0}}, "projects": {
        name: {"latest": record(name), "definition": {"catalog": {"modules": [{"cases": [{"id": "N-API-001"}]}]}},
               "failures": {"items": []}} for name in names}}


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.config = {"limits": dict(DEFAULT_LIMITS)}

    def test_redacts_known_secrets_and_credential_shapes(self):
        secret = "opaque-token-value-123456"
        value = {"message": "Bearer " + secret + " api_key=bad-private-value from 192.0.2.2 user@example.test",
                 "run": RUN, "spec": "products/node/tests/api.spec.ts:12", "known": secret}
        text = json.dumps(sanitize(value, (secret,)))
        for forbidden in (secret, "bad-private-value", "192.0.2.2", "user@example.test"):
            self.assertNotIn(forbidden, text)
        self.assertIn(RUN, text)
        self.assertIn("api.spec.ts:12", text)

    def test_counts_do_not_claim_documented_cases_are_implemented(self):
        project = {"catalog": {"modules": [{"cases": [{"id": "N-API-001"}, {"id": "N-API-002"}]}]}}
        result = coverage_observations(project, {"cases": [{"case_ids": ["N-API-001", "N-API-003"]}, {"case_ids": []}]})
        self.assertEqual(result["documented_not_observed"], ["N-API-002"])
        self.assertEqual(result["observed_not_documented"], ["N-API-003"])
        self.assertEqual(result["unmapped_executions"], 1)

    def test_skipped_flaky_and_expected_failures_need_investigation(self):
        for outcome in ("skipped", "flaky", "expected-failure", "not-run", "interrupted", "unexpected"):
            with self.subTest(outcome=outcome):
                self.assertTrue(attention(record(outcome=outcome)))
        self.assertFalse(attention(record(outcome="expected")))

    def test_running_is_deferred_and_blocked_has_no_test_outcome(self):
        self.assertFalse(attention(record(stage="running", cases=False)))
        self.assertTrue(attention(record(stage="preflight-services", cases=False)))

    def test_full_suite_preflight_failure_is_investigated_once(self):
        value = packet("node", "wallet")
        for project in value["projects"].values():
            project["latest"] = record(stage="preflight-services", scope="__full__", cases=False)
        selected = select_work(value, {}, self.config, now=10000000)
        self.assertEqual(len([item for item in selected if item["kind"] == "failure"]), 1)
        self.assertEqual(selected[0]["initial_classification"], "environment")

    def test_failure_and_coverage_can_share_one_investigation(self):
        selected = select_work(packet("node"), {}, self.config, now=10000000)
        self.assertEqual(len(selected), 1)
        self.assertTrue(selected[0]["review_coverage"])

    def test_coverage_is_not_starved_by_failures_in_another_project(self):
        value = packet("node", "wallet")
        state = {"coverage": {"node": {"checked_at": 9999999}}}
        selected = select_work(value, state, self.config, now=10000000)
        self.assertEqual({(item["project"], item["kind"]) for item in selected}, {("node", "failure"), ("wallet", "coverage")})

    def test_retry_cooldown_and_new_source_commit(self):
        value = packet("node")
        first = select_work(value, {}, self.config, now=10000000)[0]
        state = {"work": {first["fingerprint"]: {"status": "blocked", "checked_at": 10000000}},
                 "coverage": {"node": {"checked_at": 10000000}}}
        self.assertEqual(select_work(value, state, self.config, now=10000001), [])
        value["projects"]["node"]["latest"]["config"]["tester_commit"] = "c" * 40
        self.assertEqual(len(select_work(value, state, self.config, now=10000002)), 1)

    def test_published_pr_is_rechecked_after_a_bounded_cooldown(self):
        value = packet("node")
        first = select_work(value, {}, self.config, now=10000000)[0]
        state = {"work": {first["fingerprint"]: {"status": "published", "checked_at": 10000000}},
                 "coverage": {"node": {"checked_at": 10000000}}}
        self.assertEqual(select_work(value, state, self.config, now=10000001), [])
        later = 10000000 + self.config["limits"]["pr_recheck_seconds"] + 1
        self.assertEqual(len(select_work(value, state, self.config, now=later)), 1)

    def test_newer_success_is_not_overridden_by_old_full_batch_failure(self):
        value = packet("node")
        value["projects"]["node"]["latest"] = record(outcome="expected")
        value["projects"]["node"]["history"] = {"runs": [record(outcome="expected"), record(scope="__full__")]}
        selected = select_work(value, {}, self.config, now=10000000)
        self.assertEqual([item["kind"] for item in selected], ["coverage"])

    def test_coverage_rotation_uses_least_recently_reviewed_project(self):
        value = packet("node", "wallet", "router")
        for item in value["projects"].values():
            item["latest"] = record(outcome="expected")
        state = {"coverage": {"node": {"checked_at": 100}, "router": {"checked_at": 200}}}
        self.assertEqual(select_work(value, state, self.config, now=10000000)[0]["project"], "wallet")

    def test_blocked_coverage_honors_retry_and_rotates_to_another_project(self):
        value = packet("node", "wallet")
        for item in value["projects"].values():
            item["latest"] = record(outcome="expected")
        first = select_work(value, {}, self.config, now=10000000)[0]
        state = {"work": {first["fingerprint"]: {"status": "blocked", "checked_at": 10000000}}}
        self.assertEqual(select_work(value, state, self.config, now=10000001)[0]["project"], "wallet")


class PublishedCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.directory = self.root / "projects/node/runs" / RUN / "errors"
        self.directory.mkdir(parents=True)
        with (self.directory / "node.csv").open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["项目", "失败用例", "测试文件", "错误摘要", "错误堆栈"])
            writer.writerow(["node", "N-API-001", "products/node/tests/api.spec.ts", "expected ready", "not ready"])

    def test_only_published_sanitized_export_is_read(self):
        value = local_published_failures(self.root, "node", "node", RUN)
        self.assertTrue(value["available"])
        self.assertEqual(value["items"][0]["message"], "expected ready")

    def test_invalid_scope_and_traversal_are_rejected(self):
        for project, scope, run in (("../private", "node", RUN), ("node", "wallet", RUN), ("node", "node", "../private")):
            self.assertFalse(local_published_failures(self.root, project, scope, run)["available"])

    def test_any_symlink_in_export_path_is_rejected(self):
        real = self.root / "actual"
        (self.directory / "node.csv").rename(real)
        (self.directory / "node.csv").symlink_to(real)
        self.assertFalse(local_published_failures(self.root, "node", "node", RUN)["available"])

    def test_collector_falls_back_only_for_missing_endpoint(self):
        calls = []
        config = {"tester_config": "/private/config", "projects": {"node": {}}, "limits": dict(DEFAULT_LIMITS),
                  "published_report_root": str(self.root)}

        def api(path, query=None):
            calls.append(path)
            if path == "overview":
                return {"projects": {"node": {}}, "queue": {}}
            if path.endswith("/failures"):
                raise HTTPError("https://example.test", 404, "missing", {}, io.BytesIO())
            if path.endswith("/runs"):
                return {"runs": [record()], "next_cursor": "more"}
            if "/runs/" in path:
                return record()
            return {"catalog": {"modules": []}}

        with patch("tester.connection_settings", return_value=("https://example.test", "private-fixture-token")):
            value = Collector(config, api).collect()
        self.assertTrue(value["projects"]["node"]["failures"]["available"])
        self.assertIn("%2B0800/failures", calls[-1])
        self.assertEqual(value["projects"]["node"]["history"]["next_cursor"], "more")

    def test_auth_failure_never_falls_back_to_local_data(self):
        config = {"tester_config": "/private/config", "projects": {"node": {}}, "limits": dict(DEFAULT_LIMITS)}

        def api(path, query=None):
            if path == "overview":
                return {"projects": {"node": {}}}
            if path.endswith("/failures"):
                raise HTTPError("https://example.test", 401, "unauthorized", {}, io.BytesIO())
            if path.endswith("/runs"):
                return {"runs": [record()]}
            if "/runs/" in path:
                return record()
            return {}

        with self.assertRaises(HTTPError):
            Collector(config, api).collect()


if __name__ == "__main__":
    unittest.main()
