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
import project_proposal as proposal

REPO = "org/app"
DOC = "docs/plan.md"


def scope(repo=REPO):
    return {"repository": repo, "document_paths": [DOC], "index_paths": ["docs/index.md"],
            "required_checks": ["upstream/github-actions/test"], "review_required": True}


def document():
    return {"summary": "分批发布", "background": "控制风险", "recommendation": "先灰度", "options": ["A", "B"],
            "flow": ["灰度", "观察", "放量"], "estimated_time": "2 小时", "estimated_cost": "约 3 美元",
            "change_scope": ["登录页"], "risks": ["兼容旧账号"], "rollback": "切换到老版本",
            "comparison": [{"option": "A", "reason": "风险低"}, {"option": "B", "reason": "上线快"}],
            "design_scope": [scope()], "acceptance_criteria": [{"id": "AC-1", "description": "可登录"}],
            "test_plan": [{"id": "TEST-1", "kind": "unit", "acceptance_criteria": ["AC-1"],
                           "location": "login.test", "expected": "通过"}]}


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
        self.documents = {}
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
        if path == "/api/project/gates/proposal":
            return {**copy.deepcopy(self.approval["proposal_snapshot"]), "task_id": 2, "project_id": 1,
                    "document": copy.deepcopy(self.documents[params["proposal_id"]]), "current_gate": copy.deepcopy(self.approval)}
        return copy.deepcopy({"/api/project/task/one": self.task, "/api/project/task/content": self.content,
                              "/api/project/execution/one": self.execution,
                              "/api/dialog/msg/list": {"list": self.messages}}[path])

    def submit(self, config, method, path, params):
        self.assertEqual((method, path), ("POST", "/api/project/gates/submit"))
        self.assertEqual(set(params), {"task_id", "revision", "document", "sha256"})
        self.assertEqual(params["revision"], self.approval["revision"])
        doc = json.loads(params["document"])
        self.assertEqual(params["document"], gate.canonical(doc))
        sha = gate.digest(doc)
        self.assertEqual(params["sha256"], sha)
        if sha == self.approval.get("proposal_sha256"):
            return {"created": False, "gate": copy.deepcopy(self.approval)}
        pid = 101 + len(self.documents)
        self.documents[pid] = doc
        ref = {"source": "structured", "schema_version": 2, "proposal_id": pid, "sha256": sha,
               "proposal_version": sha[:16], "submitted_revision": params["revision"] + 1}
        self.approval.update(status="pending", revision=params["revision"] + 1, decided_at=None, decided_by=None,
                             evidence="", proposal_id=pid, proposal_sha256=sha, proposal_mode="structured",
                             proposal_version=sha[:16], proposal_snapshot=ref)
        return {"created": True, "gate": copy.deepcopy(self.approval)}

    def decision(self, result="approved", evidence="已核对风险"):
        self.approval.update(status=result, decided_at="2027-01-01 12:00:00", decided_by=3,
                             revision=self.approval["revision"] + 1, evidence=evidence)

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
            self.approval.update(status="pending", revision=3, decided_by=None, decided_at=None, evidence="")
            data = document()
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
            self.patch(proposal, "request_api", side_effect=self.submit)
            self.patch(lifecycle, "ensure_task_dialog_id", return_value=4)
            self.assertEqual(run("record", "--kind", "solution", "--file", str(payload), "--publish"), 0)
            self.assertIsNone(lifecycle.record_for(lifecycle.load_state(path), "design_pull_request"))
            self.assertEqual(run("approve", "--by", "3", "--reference", "3"), 1)
            self.assertEqual(len(self.messages), 2)
            self.decision()
            self.assertEqual(run("approve", "--by", "3", "--reference", "101"), 0)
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

    def structured(self, change=None, previous=None, base_revision=None):
        if not self.documents:
            self.approval.update(status="pending", revision=3, decided_by=None, decided_at=None, evidence="")
        binding, current, _ = gate.project_context(self.state, {}, discussion=False)
        data = dict(document(), task_binding=binding, agent={"source_tool": "codex", "models": []}, schema_version=2)
        data.update(change or {})
        record = self.record("solution", data)
        with mock.patch.object(proposal, "request_api", side_effect=self.submit):
            receipt = proposal.submit(self.state, {}, record, current, previous, base_revision)
        return record, receipt

    def test_rejection_must_be_answered_and_retry_cannot_reopen_a_decision(self):
        first, receipt = self.structured()
        self.assertTrue(receipt["created"])
        self.assertEqual(receipt["status"], "pending")
        self.assertEqual(proposal.status(self.state, {}, first)["next_step"], "wait_for_review")
        self.decision("rejected", "请说明停止条件")
        feedback = proposal.status(self.state, {}, first)
        self.assertNotIn("document", feedback)
        self.assertTrue(feedback["matches_local"])
        self.assertEqual(feedback["next_step"], "revise")
        self.assertEqual(feedback["evidence"], "请说明停止条件")
        _, retry = self.structured(previous=first)
        self.assertFalse(retry["created"])
        self.assertEqual(retry["status"], "rejected")
        with self.assertRaisesRegex(gate.ProjectApiError, "revision_note"):
            self.structured({"rollback": "新条件"}, first)
        change = {"rollback": "错误率超限时回滚", "revision_note": "已给出停止条件"}
        second, receipt = self.structured(change, first)
        self.assertNotEqual(first["proposal_id"], second["proposal_id"])
        self.assertEqual(receipt["revision"], 6)
        self.decision()
        result = proposal.status(self.state, {}, second, include_document=True)
        self.assertEqual(result["document"]["rollback"], change["rollback"])
        self.assertEqual(result["next_step"], "verify_approval")
        self.assertEqual(proposal.status(self.state, {}, first)["next_step"], "check_version")
        self.assertEqual(len(self.documents), 2)

    def rejected_revision(self):
        first, _ = self.structured()
        self.decision("rejected", "明确回滚条件\r\n　\n  验收范围  ")
        self.approval.update(revision_request={"proposal_id": first["proposal_id"], "decision_revision": 5, "count": 2},
                             revision=6, reviewer_id=8)
        return first

    def test_revision_uses_the_verified_rejection_and_leaves_answers_blank(self):
        first = self.rejected_revision()
        before = copy.deepcopy(self.state)
        result = proposal.revision(self.state, {})
        self.assertEqual(self.state, before)
        self.assertEqual((result["base_revision"], result["reviewer_id"], result["decided_by"]), (6, 8, 3))
        self.assertEqual(result["proposal_sha256"], first["sha256"])
        draft = result["draft"]
        self.assertEqual(set(draft), set(document()) | {"revision_note", "revision_response"})
        self.assertEqual(draft["revision_note"], "")
        response = draft["revision_response"]
        self.assertEqual(response["proposal_id"], first["proposal_id"])
        self.assertEqual(response["decision_revision"], 5)
        self.assertEqual(response["items"], [{"request": text, "outcome": "", "response": "", "evidence": ""}
                                             for text in ["明确回滚条件", "验收范围"]])
        self.assertEqual(proposal.status(self.state, {}, first)["revision_request"], self.approval["revision_request"])
        draft.update(rollback="超限回滚", revision_note="增加阈值并保留范围")
        response["items"][0].update(outcome="changed", response="增加停止阈值", evidence="回滚方案")
        response["items"][1].update(outcome="retained", response="沿用灰度范围", evidence="AC-1")
        for change in [dict(draft, revision_response=dict(response, decision_revision=6)),
                       dict(draft, revision_response=dict(response, items=response["items"][::-1])),
                       dict(draft, revision_response=dict(response, items=response["items"][:1])),
                       {"revision_note": "只写了摘要"}]:
            with self.assertRaisesRegex(gate.ProjectApiError, "逐项回应"):
                self.structured(change, base_revision=6)
        self.assertEqual(len(self.documents), 1)
        revised, receipt = self.structured(draft, base_revision=6)
        self.assertEqual(receipt["status"], "pending")
        with self.assertRaisesRegex(gate.ProjectApiError, "只有当前被退回"):
            proposal.revision(self.state, {})
        with self.assertRaisesRegex(gate.ProjectApiError, "逐项回应"):
            self.structured({"revision_note": "漏答"}, previous=revised)
        changed = copy.deepcopy(draft)
        changed["revision_response"]["items"][1]["evidence"] = "AC-1 和 TEST-1"
        third, _ = self.structured(changed, previous=revised)
        self.decision("rejected", "补充验证时间")
        self.approval.pop("revision_request")
        ordinary = proposal.revision(self.state, {})["draft"]
        self.assertNotIn("revision_response", ordinary)
        self.assertEqual(ordinary["revision_note"], "")
        self.assertEqual(ordinary["rollback"], "超限回滚")
        with self.assertRaisesRegex(gate.ProjectApiError, "没有要求"):
            self.structured(draft, previous=third)

    def test_incomplete_or_invented_revision_cannot_reach_the_submit_endpoint(self):
        first = self.rejected_revision()
        data = proposal.revision(self.state, {})["draft"]
        data["revision_note"] = "补充"
        response = data["revision_response"]
        for item in response["items"]:
            item.update(outcome="changed", response="增加阈值", evidence="回滚方案")
        for key, value in [("request", "　"), ("request", "验收范围"), ("outcome", "approved"), ("evidence", []),
                           ("response", "字"*1001), ("evidence", "  "), ("extra", "意外字段")]:
            invalid = copy.deepcopy(data)
            invalid["revision_response"]["items"][0][key] = value
            index = 2 if key == "request" and value == "验收范围" else 1
            with self.subTest(key=key), self.assertRaisesRegex(gate.ProjectApiError, f"第 {index} 条"):
                self.structured(invalid, first)
        for bad in [None, {}, dict(response, proposal_id=True), dict(response, items=[]), dict(response, extra=True)]:
            with self.assertRaisesRegex(gate.ProjectApiError, "revision_response"):
                self.structured(dict(data, revision_response=bad), first)
        self.assertEqual(len(self.documents), 1)

    def test_recovery_stops_on_changed_binding_invalid_request_or_racing_decision(self):
        self.rejected_revision()
        for change in [{"count": 3}, {"count": True}, {"decision_revision": 4}, {"proposal_id": 102}]:
            with mock.patch.dict(self.approval["revision_request"], change), self.assertRaises(gate.ProjectApiError):
                proposal.revision(self.state, {})
        with mock.patch.dict(self.content, {"content": "已变更"}), self.assertRaisesRegex(gate.ProjectApiError, "任务已变化"):
            proposal.revision(self.state, {})
        def race(*args):
            result = self.project(*args)
            if "current_gate" in result:
                result["current_gate"].pop("revision_request")
            return result
        with mock.patch.object(gate, "request_api", side_effect=race), self.assertRaisesRegex(gate.ProjectApiError, "重新读取"):
            proposal.revision(self.state, {})

    def test_revision_cli_reads_by_state_or_ids_without_overwriting_or_publishing(self):
        self.rejected_revision()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            target = Path(directory) / "draft.json"
            lifecycle.write_json(path, self.state)
            before = path.read_bytes()
            def invoke(*args, expected=0):
                argv = ["lifecycle", "proposal-revision", *map(str, args)]
                with mock.patch.object(sys, "argv", argv), mock.patch("builtins.print") as output:
                    self.assertEqual(lifecycle.main(), expected)
                    if not expected:
                        return json.loads(output.call_args.args[0])
            with mock.patch.object(proposal, "request_api") as post:
                view = invoke("--state", path)
                saved = invoke("--project-id", 1, "--task-id", 2, "--output", target)
                self.assertNotIn("draft", saved)
                self.assertEqual(view["draft"], lifecycle.read_json(target))
                self.assertEqual(target.stat().st_mode & 0o777, 0o600)
                target.write_text("已有草稿")
                invoke("--state", path, "--output", target, expected=1)
                invoke("--state", path, "--task-id", 2, expected=1)
                invoke("--project-id", 1, expected=1)
                invoke("--project-id", 3, "--task-id", 2, expected=1)
                post.assert_not_called()
            self.assertEqual(target.read_text(), "已有草稿")
            self.assertEqual(path.read_bytes(), before)

    def test_structured_approval_is_independent_of_chat_and_checks_every_remote_fact(self):
        record, _ = self.structured()
        self.decision()
        gate.request_api.reset_mock()
        approved, _ = lifecycle.current_approval(self.state, {})
        self.assertEqual(approved["proposal_id"], 101)
        self.assertNotIn("solution_message_id", approved)
        self.assertNotIn("/api/dialog/msg/list", [call.args[2] for call in gate.request_api.call_args_list])
        self.assertEqual(approved["solution_sha256"], record["sha256"])
        with mock.patch.dict(self.documents[101], rollback="不同正文"):
            with self.assertRaises(gate.ProjectApiError):
                lifecycle.current_approval(self.state, {})
        for change in ({"proposal_id": 777}, {"proposal_sha256": "0"*64}, {"status": "rejected"},
                       {"proposal_snapshot": None}, {"decided_by": 0}, {"revision": 4}, {"blocker": "proposal"}):
            with self.subTest(change=change), mock.patch.dict(self.approval, change):
                with self.assertRaises(gate.ProjectApiError):
                    lifecycle.current_approval(self.state, {})
        # A newly approved message with a matching marker cannot replace a structured reference.
        with mock.patch.dict(self.approval, {"proposal_id": None, "proposal_mode": None,
                                            "evidence": "solution:" + record["sha256"][:16]}):
            with self.assertRaises(gate.ProjectApiError):
                lifecycle.current_approval(self.state, {})
        with mock.patch.dict(self.content, content="任务新版本"):
            with self.assertRaises(gate.ProjectApiError):
                lifecycle.current_approval(self.state, {})
        for change in ({"current_gate": None}, {"task_id": 3}, {"project_id": 5}, {"source": "task_description"}):
            detail = self.project({}, "GET", "/api/project/gates/proposal", {"proposal_id": 101})
            with self.subTest(change=change), mock.patch.object(gate, "request_api", return_value={**detail, **change}):
                with self.assertRaises(gate.ProjectApiError):
                    gate.read_proposal(self.state, {}, self.approval)

    def test_stale_or_incomplete_revisions_stop_without_overwriting_another_workspace(self):
        current, _ = self.structured()
        with self.assertRaisesRegex(gate.ProjectApiError, "base-revision"):
            self.structured({"rollback": "另一个改动"})
        with self.assertRaisesRegex(gate.ProjectApiError, "关卡已更新"):
            self.structured({"rollback": "另一个改动"}, base_revision=3)
        _, receipt = self.structured({"rollback": "另一个改动"}, base_revision=4)
        self.assertEqual(receipt["revision"], 5)
        self.decision()
        with self.assertRaisesRegex(gate.ProjectApiError, "方案已通过"):
            self.structured({"risks": ["其他风险"]}, current)
        for change in ({"risks": []}, {"flow": ["only"]}, {"secret": "local"}, {"document_url": "javascript:alert(1)"},
                       {"estimated_time": None}, {"change_scope": ["a"*1000]*100}):
            with self.subTest(change=change), self.assertRaises(gate.ProjectApiError):
                proposal.validate(dict(current["data"], **change))

    def test_unavailable_structured_endpoint_never_falls_back_to_chat_or_updates_the_file(self):
        self.approval.update(status="pending", revision=3, decided_by=None, decided_at=None, evidence="")
        with tempfile.TemporaryDirectory() as tmp:
            path, payload = Path(tmp) / "state.json", Path(tmp) / "solution.json"
            lifecycle.write_json(path, self.state)
            payload.write_text(json.dumps(document()))
            before = path.read_bytes()
            argv = ["prog", "record", "--state", str(path), "--kind", "solution", "--file", str(payload), "--publish"]
            with mock.patch.object(sys, "argv", argv), mock.patch("builtins.print"), \
                    mock.patch.object(proposal, "request_api", side_effect=gate.ProjectApiError("404")) as api, \
                    mock.patch.object(lifecycle, "publish_record") as chat:
                self.assertEqual(lifecycle.main(), 1)
                api.assert_called_once()
                chat.assert_not_called()
                self.assertEqual(path.read_bytes(), before)
