"""Exercise real lifecycle decisions with isolated Project and GitHub responses."""

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import project_design_gate as gate
import project_lifecycle as lifecycle

REPO = "org/app"
DOC = "docs/plan.md"


def scope(repo=REPO):
    return {"repository": repo, "document_paths": [DOC], "index_paths": ["docs/index.md"],
            "required_checks": ["upstream/github-actions/test"], "review_required": True}


class DesignGateTests(unittest.TestCase):
    def setUp(self):
        self.state = {"schema": lifecycle.SCHEMA, "project_id": 1, "task_id": 2,
                      "stage": "approval", "records": [], "history": []}
        self.approval = {"status": "approved", "decided_by": 3, "decided_at": "2026-01-03 00:00:00",
                         "revision": 2, "reviewer_id": 3}
        self.task = {"id": 2, "project_id": 1, "name": "task", "task_user": [{"userid": 3, "owner": 1}],
                     "dialog_id": 4, "delivery_gates": {"solution": self.approval}}
        self.content = {"task_id": 2, "project_id": 1, "content": "goal", "id": 5, "created_at": "2026-01-01"}
        self.execution = {"review": None}
        self.messages = []
        self.patch(gate, "request_api", side_effect=self.project)
        self.patch(lifecycle, "load_config", return_value={})
        self.gh = self.patch(gate, "github_client").return_value
        self.gh.remote_repository.return_value = REPO
        self.api = self.gh.GitHubApi.return_value
        self.files = [{"filename": DOC, "status": "added"}]
        self.api.pages.return_value = self.files
        self.final = {"head": {"sha": "a" * 40}, "changed_files": 1, "merged_at": "merged", "updated_at": "end"}
        self.api.get.return_value = self.final
        self.report = {
            "evidence_status": "current", "check_status": "passed", "review_status": "approved",
            "pr_status": "merged", "checked_at": "2026-01-05T00:00:00Z",
            "pr": {"url": f"https://github.com/{REPO}/pull/7", "number": 7, "merged_at": "merged",
                   "updated_at": "end", "head": {"sha": "a" * 40, "repository": "fork/app"},
                   "base": {"ref": "main"}},
            "checks": {"required_policy_status": "unknown", "commit_statuses": [],
                       "check_runs": [{"effective": True, "head_sha": "a" * 40, "conclusion": "success",
                                       "source_repository": REPO, "app": "github-actions", "name": "test",
                                       "details_url": "https://github.com/org/app/actions/runs/1"}]}}
        self.gh.pr_status_report.return_value = self.report
        self.record("analysis", {k: ["example"] for k in lifecycle.REQUIRED_FIELDS["analysis"]})
        self.prepare([scope()])

    def patch(self, target, name, **kwargs):
        patch = mock.patch.object(target, name, **kwargs)
        self.addCleanup(patch.stop)
        return patch.start()

    def project(self, config, method, path, params):
        self.assertEqual(method, "GET")
        return copy.deepcopy({"/api/project/task/one": self.task, "/api/project/task/content": self.content,
                              "/api/project/execution/one": self.execution,
                              "/api/dialog/msg/list": {"list": self.messages}}[path])

    def record(self, kind, data):
        return lifecycle.add_record(self.state, kind, data, Path("fixture.json"))

    def publish(self, record):
        self.messages.append({"id": len(self.messages) + 1, "dialog_id": 4, "created_at": "2026-01-02 00:00:00",
                              "msg": {"text": lifecycle.render_record_comment(self.state, record)}})

    def prepare(self, rows):
        solution = {k: ["example"] for k in lifecycle.REQUIRED_FIELDS["solution"]}
        solution.update(design_scope=rows, task_binding=gate.project_context(self.state, {})[0])
        record = self.record("solution", solution)
        self.approval["evidence"] = "solution:" + record["sha256"][:16]
        self.publish(record)
        self.design = lifecycle.capture_design(self.state, {}, 7)
        self.publish(self.design)

    def blocked(self, target="implementation"):
        before = copy.deepcopy(self.state)
        with self.assertRaises(gate.ProjectApiError):
            lifecycle.advance(self.state, target)
        self.assertEqual(before, self.state)

    def test_ordinary_entry_resume_and_both_rollbacks_recheck(self):
        for source in ("approval", "implementation", "verification", "delivery"):
            with self.subTest(source=source):
                self.state["stage"] = source
                self.approval["status"] = "pending"
                self.blocked()
                self.approval["status"] = "approved"
                lifecycle.advance(self.state, "implementation")
                self.assertEqual(self.state["approval"]["decided_by"], 3)
        self.assertEqual(self.state["stage"], "implementation")
        self.assertTrue(self.state["history"][-1]["rollback"])

    def test_cli_failure_preserves_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            lifecycle.write_json(path, self.state)
            data = path.read_bytes()
            self.api.pages.side_effect = RuntimeError("network")
            with mock.patch.object(sys, "argv", ["lifecycle", "advance", "--state", str(path),
                                                 "--to", "implementation"]), mock.patch("builtins.print"):
                self.assertEqual(lifecycle.main(), 1)
            self.assertEqual(path.read_bytes(), data)

    def test_verification_and_delivery_do_not_use_cached_decision(self):
        lifecycle.advance(self.state, "implementation")
        self.record("implementation", {})
        self.record("documentation", {k: [] for k in lifecycle.REQUIRED_FIELDS["documentation"]})
        self.record("verification", {"passed": True, "results": [], "environment": "test", "commands": []})
        for target in ("verification", "delivery", "delivery"):
            self.approval["revision"] += 1
            self.blocked(target)
            self.approval["revision"] -= 1
            lifecycle.advance(self.state, target)

    def test_remote_evidence_required(self):
        for target, key, value in [
            (self.approval, "evidence", "approval via chat"), (self.approval, "decided_by", None),
            (self.approval, "needs_reassignment", True), (self.approval, "revision", 3),
            (self.content, "content", "new scope"), (self.task, "archived_at", "today"),
            (self.task, "task_user", []), (self.task, "delivery_gates", {}),
            (self.messages[0]["msg"], "text", "edited"), (self.messages[-1], "deleted_at", "today"),
            (self.report, "pr_status", "open"), (self.report, "evidence_status", "incomplete"),
            (self.report, "review_status", "unknown"), (self.report, "check_status", "failed"),
            (self.report["checks"]["check_runs"][0], "head_sha", "b" * 40),
            (self.report["checks"], "check_runs", []), (self.final, "changed_files", 2),
            (self.final, "updated_at", "later"), (self.final["head"], "sha", "b" * 40),
            (self.files[0], "filename", "tests/test.py"), (self.files[0], "filename", "docs/index.md"),
            (self.files[0], "status", "removed"), (self.files[0], "previous_filename", "code.py"),
        ]:
            with self.subTest(key=key, value=value), mock.patch.dict(target, {key: value}):
                self.blocked()
        self.files.append({"filename": "test.py", "status": "modified"})
        self.final["changed_files"] = 2
        self.blocked()

    def test_concurrent_change_after_github_read_is_rejected(self):
        def race(*args):
            self.approval["status"] = "rejected"
            return self.report
        self.gh.pr_status_report.side_effect = race
        self.blocked()

    def test_managed_revision_and_pause(self):
        review = {"project_id": 1, "task_id": 2, "revision": 4, "repository": REPO,
                  "state": "ready", "paused": False, "gates": self.task["delivery_gates"]}
        self.execution["review"] = review
        self.prepare([scope()])
        lifecycle.advance(self.state, "implementation")
        for update in ({"revision": 5}, {"paused": True}, {"gates": {}}, {"task_id": 99}):
            with mock.patch.dict(review, update):
                self.blocked()
        self.execution["review"] = None
        self.blocked()
        self.execution.clear()
        self.blocked()

    def test_only_latest_remote_design_is_valid(self):
        self.assertIs(lifecycle.capture_design(self.state, {}, 7), self.design)
        self.messages[-1]["msg"]["text"] = self.messages[-1]["msg"]["text"].replace("a" * 40, "b" * 40)
        self.blocked()

    def test_multi_repository_coverage_and_feature_separation(self):
        other = "org/second"
        self.prepare([scope(), scope(other)])
        self.blocked()
        data = dict(self.design["data"], repository=other, url=f"https://github.com/{other}/pull/7")
        second = self.record("design_pull_request", data)
        self.publish(second)
        self.assertIs(lifecycle.record_for(self.state, "design_pull_request", REPO), self.design)
        with mock.patch.object(gate, "checkout_map", return_value={REPO: Path.cwd(), other: Path.cwd()}), \
                mock.patch.object(gate, "github_design", side_effect=[self.design["data"], data]):
            lifecycle.advance(self.state, "implementation")
        self.record("verification", {"passed": True, "commands": ["check"], "results": ["ok"],
                                     "environment": "test", "source_revisions": {REPO: "c"*40, other: "d"*40}})
        for repo, sha in ((REPO, "c"*40), (other, "d"*40)):
            feature = {"repository": repo, "branch": "main", "commit_sha": sha, "verification_commit_sha": sha,
                       "number": 8, "url": f"https://github.com/{repo}/pull/8"}
            with self.assertRaises(gate.ProjectApiError):
                self.record("pull_request", dict(feature, number=7, url=f"https://github.com/{repo}/pull/7"))
            with self.assertRaises(gate.ProjectApiError):
                self.record("pull_request", dict(feature, verification_commit_sha="0"*40))
            self.record("pull_request", feature)
        self.assertEqual(2, sum(r["kind"] == "pull_request" for r in self.state["records"]))

    def test_cli_publishes_and_reads_back_a_realistic_sequence(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            payload = Path(tmp) / "solution.json"
            data = dict(lifecycle.record_for(self.state, "solution")["data"])
            data["summary"] = "New solution"
            payload.write_text(json.dumps(data))
            lifecycle.write_json(path, self.state)

            def api(config, method, endpoint, params):
                if method == "GET":
                    return self.project(config, method, endpoint, params)
                self.assertEqual(endpoint, "/api/dialog/msg/sendtext")
                self.messages.append({"id": len(self.messages) + 1, "dialog_id": 4,
                                      "created_at": "2026-01-02 12:30:00", "msg": {"text": params["text"]}})

            def run(command, *args):
                argv = ["lifecycle", command, "--state", str(path), *args]
                with mock.patch.object(sys, "argv", argv), mock.patch("builtins.print"):
                    return lifecycle.main()

            self.patch(lifecycle, "request_api", side_effect=api)
            self.patch(lifecycle, "ensure_task_dialog_id", return_value=4)
            self.assertEqual(run("record", "--kind", "solution", "--file", str(payload), "--publish"), 0)
            self.assertIsNone(lifecycle.record_for(lifecycle.load_state(path), "design_pull_request"))
            self.assertEqual(run("approve", "--by", "3", "--reference", "3"), 1)
            self.approval["evidence"] = self.messages[-1]["msg"]["text"].split("`solution:")[1].split("`")[0]
            self.approval["evidence"] = "solution:" + self.approval["evidence"]
            self.assertEqual(run("approve"), 0)
            self.assertEqual(run("advance", "--to", "implementation"), 1)
            self.assertEqual(run("design-pr", "--number", "7", "--publish"), 0)
            count = len(self.messages)
            self.assertEqual(run("design-pr", "--number", "7", "--publish"), 0)
            self.assertEqual(len(self.messages), count)
            self.assertEqual(run("advance", "--to", "implementation"), 0)
            self.assertEqual(lifecycle.load_state(path)["stage"], "implementation")

    def test_missing_or_duplicate_checkouts_and_stale_head(self):
        with mock.patch.object(gate, "checkout_map", return_value={}):
            self.blocked()
        with self.assertRaises(gate.ProjectApiError):
            lifecycle.advance(self.state, "implementation", checkouts=[Path.cwd()])
        self.final["head"]["sha"] = self.report["pr"]["head"]["sha"] = "d"*40
        self.report["checks"]["check_runs"][0]["head_sha"] = "d"*40
        self.blocked()

    def test_rework_archives_previous_verification(self):
        previous = self.record("verification", {"passed": True, "environment": "test", "commands": [], "results": []})
        self.state["stage"] = "delivery"
        lifecycle.advance(self.state, "implementation")
        self.assertIsNone(lifecycle.record_for(self.state, "verification"))
        self.assertIn(previous, self.state["previous_records"])
