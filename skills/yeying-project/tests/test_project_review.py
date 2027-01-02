import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
import project_api  # noqa: E402
import project_review  # noqa: E402


class ProjectReviewTest(unittest.TestCase):
    def invoke(self, args, response, success=True):
        out, error = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "argv", ["project_api.py", *args]), \
                mock.patch.object(project_api, "load_config", return_value={}), \
                mock.patch.object(project_api, "request_api", return_value=response) as call, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(error):
            self.assertEqual(project_api.main(), 0 if success else 1, error.getvalue())
        self.assertNotIn("private-value", out.getvalue() + error.getvalue())
        if not success:
            self.assertEqual("", out.getvalue())
            self.assertIn("错误", error.getvalue())
        return call, json.loads(out.getvalue()) if success else error.getvalue()

    @staticmethod
    def snapshot():
        return {
            "server_time": "2026-12-26T12:00:00Z",
            "review": {"task_id": 12, "revision": 4, "follow_up_version": 0, "risk": {"level": "high"},
                       "permissions": {"manage": False}, "goal": "复核部署", "missing": ["ci"],
                       "report": {"status": "succeeded", "session_id": "private-value"},
                       "gates": {"solution": {"revision": 3, "status": "pending", "internal": "private-value"}},
                       "evidence": {"ci": {"status": "unverified", "details": "private-value"}}},
            "events": ["private-value"], "runs": ["private-value"], "messages": ["private-value"],
            "budget": {"limits": {"max_runs": 3}, "request_blockers": [], "internal": "private-value"},
        }

    @staticmethod
    def follow_options():
        return ["execution-follow-up", "--task-id", "12", "--revision", "4", "--follow-up-version", "0",
                "--owner-id", "7", "--review-at", "2030-12-26T18:00:00+08:00", "--reason", " 缺测试 ",
                "--next-action", "补测", "--resume-when", "回归通过"]

    def test_compact_read_uses_a_single_agent_request_and_explicit_project_profile(self):
        for extra, profile in (([], "agent"), (["--profile", "project"], "project")):
            request, result = self.invoke(["execution-review", "--task-id", "12", *extra], self.snapshot())
            request.assert_called_once_with({}, "GET", "/api/project/execution/one",
                                            {"task_id": 12, "view": "review"}, profile=profile)
            self.assertEqual(result["review"]["report"], {"status": "succeeded"})
            self.assertEqual(result["review"]["evidence"], {"ci": {"status": "unverified"}})
            self.assertEqual(result["review"]["missing"], ["ci"])
            self.assertEqual(result["budget"]["limits"]["max_runs"], 3)

    def test_unknown_or_cross_task_views_fail_without_printing_history(self):
        for response in ({"events": ["private-value"]}, {"review": None}, [],
                         *[{**self.snapshot(), "review": {**self.snapshot()["review"], **change}} for change in
                           [{"task_id": 15}, {"revision": True}, {"follow_up_version": -1}, {"gates": "private-value"}]]):
            request, _ = self.invoke(["execution-review", "--task-id", "12"], response, False)
            self.assertEqual(request.call_count, 1)

    def test_nested_budget_and_next_step_preserve_unknowns_and_filter_internal_fields(self):
        data = self.snapshot()
        data["review"]["next_step"] = {"action": "reassign_reviewer", "owner_ids": [7], "raw": "private-value"}
        data["review"]["gates"]["solution"]["needs_reassignment"] = True
        data["budget"].update({
            "limits": {"max_runs": 3, "notes": "private-value"},
            "usage": {"total_tokens": None, "reported_total_tokens": 12, "billing_verified": False,
                      "identity": "private-value"},
            "remaining": {"runs": 1, "session_id": "private-value"},
        })
        _, result = self.invoke(["execution-review", "--task-id", "12"], data)
        self.assertEqual({"action": "reassign_reviewer", "owner_ids": [7]}, result["review"]["next_step"])
        self.assertTrue(result["review"]["gates"]["solution"]["needs_reassignment"])
        self.assertEqual({"total_tokens": None, "reported_total_tokens": 12, "billing_verified": False},
                         result["budget"]["usage"])
        self.assertEqual({"runs": 1}, result["budget"]["remaining"])
        data["budget"]["usage"] = "private-value"
        self.invoke(["execution-review", "--task-id", "12"], data, False)

    def test_empty_optional_evidence_is_normalized(self):
        data = self.snapshot()
        data["review"]["evidence"] = []
        self.assertEqual(project_review.review_view(data, 12)["review"]["evidence"], {})

    @staticmethod
    def waits():
        return {
            "view": "solution_waits", "project_id": 8, "server_time": "2027-01-01T12:00:00.000000Z",
            "queues": {
                "mine": {"total": 3, "unknown": 1, "oldest": {
                    "task_id": 14, "project_id": 8, "name": "核对方案", "owner_ids": [3], "action": "review",
                    "waiting_since": "2027-01-01T11:59:00Z", "waiting_seconds": 60,
                    "proposal_snapshot": "private-value", "evidence": "private-value",
                }},
                "others": {"total": 1, "unknown": 1, "oldest": None, "identity": "private-value"},
            },
            "history": {
                "events": 4, "tasks": 1, "limit": 200, "truncated": False, "unpaired_decisions": 0,
                "review": {"count": 2, "median_seconds": 0.5, "max_seconds": 1, "raw": "private-value"},
                "revision": {"count": 1, "median_seconds": 0, "max_seconds": 0},
                "logs": ["private-value"],
            },
            "session_id": "private-value",
        }

    @staticmethod
    def daily():
        item = {"task_id": 2, "project_id": 8, "name": "发布任务", "risk_level": "high",
                "paused": False, "blocked": True, "review_at": "2027-01-02T02:00:00Z", "overdue": True,
                "evidence": "private-value", "next_action": "private-value"}
        return {
            "view": "daily", "project_id": 8, "server_time": "2027-01-02T12:00:00Z", "limit": 5,
            "reviews": {"total": 1, "items": [{**item, "reviews": ["solution", "deployment"], "waiting_since": None}]},
            "follow_ups": {"total": 1, "items": [item.copy()], "notes": "private-value"},
            "blocked": {"total": 1, "items": [item.copy()]}, "identity": "private-value",
        }

    def test_daily_is_one_scoped_read_and_one_task_can_need_different_actions(self):
        call, result = self.invoke(["execution-daily", "--project-id", "8"], self.daily())
        call.assert_called_once_with({}, "GET", "/api/project/execution/workbench",
                                     {"project_id": 8, "view": "daily"}, profile="project")
        self.assertEqual(result["reviews"]["items"][0]["reviews"], ["solution", "deployment"])
        self.assertIsNone(result["reviews"]["items"][0]["waiting_since"])
        self.assertTrue(result["follow_ups"]["items"][0]["overdue"])
        self.assertEqual(result["blocked"]["total"], 1)
        call, _ = self.invoke(["execution-daily", "--project-id", "-1"], None, False)
        call.assert_not_called()
        data = self.daily()
        data["reviews"] = {"total": 0, "items": []}
        row = data["blocked"]["items"][0]
        data["blocked"] = {"total": 52, "items": [{**row, "task_id": n} for n in range(1, 6)]}
        result = project_review.daily_view(data, 8)
        self.assertEqual(len(result["blocked"]["items"]), 5)
        self.assertEqual(result["blocked"]["total"], 52)

    def test_daily_rejects_old_unscoped_mismatched_or_duplicate_groups(self):
        data = self.daily()
        for change in ({"view": "other"}, {"project_id": 9}, {"server_time": None}, {"limit": 6},
                       {"reviews": None}, {"blocked": {"total": True, "items": []}},
                       {"follow_ups": {"total": 2, "items": data["follow_ups"]["items"] * 2}}):
            self.invoke(["execution-daily", "--project-id", "8"], {**data, **change}, False)
        for group, change in (("reviews", {"reviews": ["unknown"]}), ("reviews", {"paused": True}),
                              ("reviews", {"project_id": 9}), ("reviews", {"waiting_since": "invalid"}),
                              ("blocked", {"blocked": False}), ("blocked", {"task_id": 0}),
                              ("follow_ups", {"review_at": None}), ("follow_ups", {"name": ["private-value"]})):
            data = self.daily()
            data[group]["items"][0].update(change)
            with self.assertRaises(project_review.ReviewError):
                project_review.daily_view(data, 8)

    def test_waits_use_one_scoped_regular_read_and_omit_materials(self):
        call, result = self.invoke(["execution-waits", "--project-id", "8"], self.waits())
        call.assert_called_once_with({}, "GET", "/api/project/execution/workbench",
                                     {"view": "solution_waits", "project_id": 8}, profile="project")
        self.assertEqual(result["queues"]["mine"]["oldest"]["owner_ids"], [3])
        self.assertEqual(result["queues"]["others"], {"total": 1, "unknown": 1, "oldest": None})
        self.assertEqual(result["history"]["review"], {"count": 2, "median_seconds": 0.5, "max_seconds": 1})
        self.assertEqual(result["history"]["revision"]["max_seconds"], 0)
        call, _ = self.invoke(["execution-waits", "--project-id", "0"], None, False)
        call.assert_not_called()

    def test_waits_do_not_estimate_from_a_page_or_accept_another_projects_task(self):
        for value in ({"items": ["private-value"]}, {**self.waits(), "project_id": 2},
                      {**self.waits(), "server_time": "bad"}, {**self.waits(), "queues": {}}):
            call, _ = self.invoke(["execution-waits", "--project-id", "8"], value, False)
            self.assertEqual(call.call_count, 1)
        for change in ({"project_id": 9}, {"owner_ids": []}, {"owner_ids": [True]}, {"task_id": -1},
                       {"name": ["private-value"]}, {"waiting_seconds": None}, {"waiting_seconds": -1},
                       {"waiting_since": "2027-01-01"}, {"action": "approve"}):
            data = self.waits()
            data["queues"]["mine"]["oldest"].update(change)
            with self.assertRaises(project_review.ReviewError):
                project_review.waits_view(data, 8)
        for change in ({"total": True}, {"unknown": 4}, {"unknown": 3}, {"oldest": None}):
            data = self.waits()
            data["queues"]["mine"].update(change)
            with self.assertRaises(project_review.ReviewError):
                project_review.waits_view(data, 8)

    def test_waits_preserve_empty_samples_and_check_history_boundaries(self):
        data = self.waits()
        empty = {"count": 0, "median_seconds": None, "max_seconds": None}
        data["history"].update({"events": 200, "truncated": True, "unpaired_decisions": 200,
                                "review": empty, "revision": empty})
        result = project_review.waits_view(data, 8)
        self.assertIsNone(result["history"]["review"]["median_seconds"])
        self.assertTrue(result["history"]["truncated"])
        for change in ({"events": 201}, {"tasks": 5}, {"truncated": 1}, {"truncated": True},
                       {"unpaired_decisions": 2}, {"limit": -1}, {"revision": None}):
            data = self.waits()
            data["history"].update(change)
            with self.assertRaises(project_review.ReviewError):
                project_review.waits_view(data, 8)
        for change in ({"count": 0}, {"count": 1}, {"count": False}, {"median_seconds": -1},
                       {"median_seconds": 0.25}, {"median_seconds": float("nan")}, {"median_seconds": 2},
                       {"max_seconds": 1.5}, {"max_seconds": None}, {"median_seconds": "private-value"}):
            data = self.waits()
            data["history"]["review"].update(change)
            with self.assertRaises(project_review.ReviewError):
                project_review.waits_view(data, 8)

    def test_review_preserves_delivery_contract_and_filters_private_fields(self):
        data = self.snapshot()
        suite = {"suite": "project", "suite_revision": "a" * 40, "case_ids": ["PJ-AUTO-014", "PJ-AUTO-015"]}
        sync = {"state": "retrying", "attempts": 2, "max_attempts": 6, "hold": "unverified",
                "failure_code": "network", "last_attempt_at": "2026-12-26T12:00:00Z", "next_at": None}
        facts = {
            "ci": {"check_count": 5, "passed": 3, "failed": 0, "pending": 2, "required_count": 6,
                   "missing_count": 1, "missing_checks": ["check:github-actions:phpunit"]},
            "tester": {"suite": "project", "suite_revision": "a" * 40, "run_id": "batch-1", "passed": 1,
                       "failed": 0, "skipped": 0, "flaky": 0, "occurred_at": 100, "missing_count": 1,
                       "missing_case_ids": ["PJ-AUTO-015"]},
            "deployment": {"deployment_id": "test", "gate_revision": 2, "environment": "test",
                           "healthy_seconds": 600, "occurred_at": 110},
        }
        data["review"].update({
            "waiting_source": "github", "permissions": {"sync_github": True, "other": "private-value"},
            "tester_required": {**suite, "secret": "private-value"},
            "github_sync": {**sync, "last_error": "private-value", "lease_token": "private-value"},
            "evidence": {kind: {"facts": {**items, "internal": "private-value"}} for kind, items in facts.items()},
        })
        data["review"]["evidence"]["ci"]["facts"]["deployment_id"] = "private-value"
        request, result = self.invoke(["execution-review", "--task-id", "12", "--profile", "project"], data)
        request.assert_called_once()
        review = result["review"]
        self.assertEqual(review["permissions"], {"sync_github": True})
        self.assertEqual(review["waiting_source"], "github")
        self.assertEqual(review["tester_required"], suite)
        self.assertEqual(review["github_sync"], sync)
        self.assertEqual({k: v["facts"] for k, v in review["evidence"].items()}, facts)

    def test_unavailable_delivery_details_are_not_invented(self):
        data = self.snapshot()
        data["review"].update({"tester_required": None, "github_sync": None})
        data["review"]["evidence"]["ci"]["facts"] = None
        _, result = self.invoke(["execution-review", "--task-id", "12"], data)
        self.assertIsNone(result["review"]["tester_required"])
        self.assertIsNone(result["review"]["github_sync"])
        self.assertIsNone(result["review"]["evidence"]["ci"]["facts"])
        for item, key in ((data["review"], "tester_required"), (data["review"], "github_sync"),
                          (data["review"]["evidence"]["ci"], "facts")):
            item[key] = "private-value"
            self.invoke(["execution-review", "--task-id", "12"], data, False)
            item[key] = None

    def test_sync_binds_revision_and_does_not_retry_without_it(self):
        args = ["execution-sync", "--task-id", "12", "--revision", "4"]
        request, _ = self.invoke(args, None)
        request.assert_called_once_with({}, "POST", "/api/project/execution/sync", {"task_id": 12, "revision": 4})
        request, _ = self.invoke([*args[:-1], "0"], None, False)
        request.assert_not_called()
        with mock.patch.object(sys, "argv", ["project_api.py", *args]), \
                mock.patch.object(project_api, "load_config", return_value={}), \
                mock.patch.object(project_api, "request_api", side_effect=project_api.ProjectApiError("任务版本已更新")) as request, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(project_api.main(), 1)
        self.assertIn("任务版本已更新", err.getvalue())
        request.assert_called_once_with({}, "POST", "/api/project/execution/sync", {"task_id": 12, "revision": 4})

    def test_inbox_preserves_scope_filter_page_and_omits_raw_payloads(self):
        response = {"page": 2, "filter": "waiting", "items": [{
            "task": {"id": 12, "name": "交付", "project_id": 3, "delivery_gates": "private-value"},
            "automation": {"revision": 4, "policy": "private-value"}, "run": {"id": 5, "identity": "private-value"},
            "follow_up": {"next_action": "补测", "resume_when": "回归通过"}, "overdue": True, "needs_proposal": True,
        }], "versions": ["private-value"]}
        args = ["execution-inbox", "--project-id", "3", "--filter", "waiting", "--page", "2"]
        request, result = self.invoke(args, response)
        request.assert_called_once_with({}, "GET", "/api/project/execution/workbench",
                                        {"project_id": 3, "filter": "waiting", "page": 2})
        self.assertEqual(result["items"][0]["follow_up"]["next_action"], "补测")
        self.assertTrue(result["items"][0]["needs_proposal"])
        self.assertEqual(result["items"][0]["run"], {"id": 5})
        response["items"][0]["task"]["project_id"] = 4
        self.invoke(args, response, False)

    def test_inbox_shows_the_solution_action_without_approval_inputs_or_raw_snapshot(self):
        card = {"status": "rejected", "revision": 5, "action": "revise", "owner_ids": [12],
                "waiting_since": "2027-01-01T12:00:00Z", "proposal_id": 7, "proposal_version": "a"*16,
                "summary": "先灰度", "return_reason": "需要明确回退条件"}
        row = {"task": {"id": 6, "project_id": 3}, "automation": {"revision": 4},
               "solution_review": {**card, "document": "private-value", "proposal_sha256": "private-value"}}
        args = ["execution-inbox", "--project-id", "3"]
        _, result = self.invoke(args, {"items": [row]})
        self.assertEqual(result["items"][0]["solution_review"], card)
        row["solution_review"] = None
        _, result = self.invoke(args, {"items": [row]})
        self.assertNotIn("solution_review", result["items"][0])
        row["solution_review"] = "invalid"
        self.invoke(args, {"items": [row]}, False)

    def test_solution_inbox_uses_one_scoped_request_and_server_wait_for_each_queue(self):
        for queue, seconds in (("mine", 0), ("others", 735), ("mine", None)):
            selected = "solution_" + queue
            args = ["execution-inbox", "--project-id", "3", "--filter", selected, "--page", "2"]
            counts = {"mine": 51, "others": 51}
            row = {"task": {"id": 6, "project_id": 3}, "automation": {"revision": 4},
                   "solution_review": {"queue": queue, "waiting_seconds": seconds, "owner_ids": [12],
                                       "document": "private-value"}}
            response = {"items": [row], "filter": selected, "total": 51, "page": 2, "last_page": 2,
                        "solution_counts": {**counts, "hidden": "private-value"}}
            request, result = self.invoke(args, response)
            request.assert_called_once_with({}, "GET", "/api/project/execution/workbench",
                                            {"project_id": 3, "filter": selected, "page": 2})
            self.assertEqual(result["solution_counts"], counts)
            self.assertEqual(result["items"][0]["solution_review"],
                             {"queue": queue, "waiting_seconds": seconds, "owner_ids": [12]})

    def test_solution_queue_rejects_inconsistent_or_unsupported_answers_without_local_filtering(self):
        args = ["execution-inbox", "--project-id", "3", "--filter", "solution_mine"]
        row = {"task": {"id": 6, "project_id": 3}, "automation": {"revision": 4},
               "solution_review": {"queue": "mine", "waiting_seconds": 97, "summary": "private-value"}}
        data = {"filter": "solution_mine", "items": [row], "total": 1, "solution_counts": {"mine": 1, "others": 4}}
        for response in ({"items": []}, {**data, "filter": "all"}, {**data, "total": 2},
                         {**data, "solution_counts": {"mine": True, "others": 4}},
                         {**data, "solution_counts": {"mine": 1, "others": -1}},
                         *[{**data, "items": [{**row, "solution_review": card}]} for card in
                           (None, {"queue": "others"}, {"queue": "mine", "waiting_seconds": -3},
                            {"queue": "mine", "waiting_seconds": True})]):
            request, _ = self.invoke(args, response, False)
            self.assertEqual(request.call_count, 1)
        _, result = self.invoke(["execution-inbox", "--project-id", "3"],
                                {"items": [{**row, "solution_review": {"queue": None, "waiting_seconds": None}}]})
        self.assertIsNone(result["items"][0]["solution_review"]["queue"])
        self.assertNotIn("solution_counts", result)

    def test_execution_history_is_one_project_request_and_keeps_only_compact_valid_waits(self):
        args = ["execution-history", "--task-id", "12"]
        raw = [{"id": 4, "kind": "solution", "action": "decision", "status": "approved", "revision": 6,
                "reviewer_id": 7, "decided_by": 7, "actor_id": 7, "evidence": "private-value" + "审" * 9900,
                "created_at": "2027-01-01T12:00:00Z", "proposal_version": "a" * 16, "legacy": False,
                "proposal_snapshot": {"document": "private-value", "sha256": "private-value"},
                "wait": {"phase": "review", "from_id": 2, "seconds": 93, "raw": "private-value"}}]
        request, result = self.invoke(args, raw)
        request.assert_called_once_with({}, "GET", "/api/project/gates/history", {"task_id": 12}, profile="project")
        self.assertEqual(result["task_id"], 12)
        self.assertEqual(result["items"][0]["wait"], {"phase": "review", "from_id": 2, "seconds": 93})
        self.assertNotIn("proposal_snapshot", result["items"][0])
        self.assertNotIn("evidence", result["items"][0])
        self.assertNotIn("private-value", json.dumps(result, ensure_ascii=False))
        for change in ({"kind": "task"}, {"revision": True}, {"action": "pending"}, {"status": "pending"},
                       {"actor_id": {"extra": "private-value"}}):
            request, _ = self.invoke(args, [{**raw[0], **change}], False)
            self.assertEqual(request.call_count, 1)
        for wait in ({"phase": "unknown", "from_id": 2, "seconds": 93}, {"phase": "review", "from_id": 0, "seconds": 93},
                     {"phase": "review", "from_id": 2, "seconds": -1}, {"phase": "revision", "from_id": 2, "seconds": 93},
                     {"phase": "review", "from_id": True, "seconds": 93}, {"phase": "review", "from_id": 4, "seconds": 0}):
            request, _ = self.invoke(args, [{**raw[0], "wait": wait}], False)
            self.assertEqual(request.call_count, 1)
        request, _ = self.invoke(args, [{**raw[0], "action": "submitted"}], False)
        self.assertEqual(request.call_count, 1)

    def test_execution_history_preserves_zero_revision_wait_and_missing_intervals(self):
        args = ["execution-history", "--task-id", "12"]
        rejected = {"id": 9, "kind": "solution", "action": "decision", "status": "rejected", "revision": 2}
        submitted = {"id": 10, "kind": "solution", "action": "submitted", "status": "pending", "revision": 3,
                     "wait": {"phase": "revision", "from_id": 9, "seconds": 0}}
        _, result = self.invoke(args, [submitted, rejected])
        self.assertEqual(result["items"], [submitted, rejected])
        _, empty = self.invoke(args, [])
        self.assertEqual(empty, {"task_id": 12, "items": []})
        for invalid in ([{**submitted, "status": "approved"}], [rejected] * 101, {"items": []}):
            self.invoke(args, invalid, False)

    def test_compact_review_shows_structured_binding_without_inline_document(self):
        response = self.snapshot()
        gate = response["review"]["gates"]["solution"]
        fields = {"proposal_id": 123, "proposal_mode": "structured", "proposal_version": "a"*16, "proposal_sha256": "a"*64}
        gate.update(fields, proposal_snapshot={"document": "private-value"})
        _, result = self.invoke(["execution-review", "--task-id", "12"], response)
        self.assertEqual(result["review"]["gates"]["solution"], dict(fields, revision=3, status="pending"))

    def test_review_filters_itemized_revision_reference_and_keeps_the_decision_revision(self):
        response = self.snapshot()
        gate = response["review"]["gates"]["solution"]
        reference = {"proposal_id": 123, "decision_revision": 2, "count": 2}
        gate.update(status="rejected", proposal_id=123, proposal_mode="structured",
                    revision_request=dict(reference, extra="private-value"))
        _, result = self.invoke(["execution-review", "--task-id", "12"], response)
        self.assertEqual(result["review"]["gates"]["solution"]["revision_request"], reference)

    def test_follow_up_uses_project_profile_and_two_versions_only_sets(self):
        response = {"version": 1, "follow_up": {"task_revision": 4, "owner_id": 7, "secret": "private-value"}}
        request, result = self.invoke(self.follow_options(), response)
        request.assert_called_once_with({}, "POST", "/api/project/execution/followup", {
            "task_id": 12, "revision": 4, "follow_up_version": 0,
            "change": {"action": "set", "owner_id": 7, "reason": "缺测试", "next_action": "补测",
                       "resume_when": "回归通过", "review_at": "2030-12-26T18:00:00+08:00"},
        })
        self.assertEqual(result["version"], 1)
        self.assertEqual(result["task_id"], 12)

    def test_follow_up_binds_the_current_gate_and_exposes_only_the_verified_source(self):
        args = self.follow_options() + ["--returned-proposal-id", "23", "--gate-revision", "6"]
        ref = {"proposal_id": 23, "gate_revision": 6}
        stored = dict(ref, proposal_version="a"*16)
        follow = {"task_revision": 4, "owner_id": 7, "returned_proposal": dict(stored, extra="private-value"),
                  "proposal_changed": False}
        call, result = self.invoke(args, {"version": 1, "follow_up": follow})
        self.assertEqual(call.call_args.args[3]["change"]["returned_proposal"], ref)
        self.assertEqual(result["follow_up"]["returned_proposal"], stored)
        snapshot = self.snapshot()
        snapshot["review"]["gates"]["solution"].update(can_link_follow_up=True, status="rejected")
        _, result = self.invoke(["execution-review", "--task-id", "12", "--profile", "project"], snapshot)
        self.assertTrue(result["review"]["gates"]["solution"]["can_link_follow_up"])
        snapshot["review"]["follow_up"] = dict(follow, proposal_changed=True)
        snapshot["review"]["gates"]["solution"].update(can_link_follow_up=False, status="pending")
        _, result = self.invoke(["execution-review", "--task-id", "12"], snapshot)
        self.assertTrue(result["review"]["follow_up"]["proposal_changed"])
        self.assertNotIn("can_link_follow_up", result["review"]["gates"]["solution"])
        for change in [{"proposal_changed": True}, {"proposal_changed": 1},
                       {"returned_proposal": dict(stored, gate_revision=5)},
                       {"returned_proposal": dict(stored, proposal_id=24)},
                       {"returned_proposal": dict(stored, proposal_version="old")}]:
            call, error = self.invoke(args, {"version": 1, "follow_up": {**follow, **change}}, False)
            self.assertEqual(call.call_count, 1)
            self.assertIn("execution-review", error)

    def test_rejected_proposal_follow_up_requires_both_identifiers_before_writing(self):
        for extra in [["--gate-revision", "1"], ["--returned-proposal-id", "23"],
                      ["--returned-proposal-id", "23", "--gate-revision", "0"]]:
            call, error = self.invoke(self.follow_options() + extra, {}, False)
            call.assert_not_called()
            self.assertIn("--gate-revision", error)

    def test_invalid_follow_up_is_rejected_before_any_network_request(self):
        for option, value in (("--owner-id", "0"), ("--task-id", "-1"), ("--revision", "0"),
                              ("--follow-up-version", "-1"), ("--reason", " "), ("--next-action", "x" * 501),
                              ("--resume-when", " "), ("--review-at", "2030-12-25T11:12:13"),
                              ("--review-at", "2030-02-30T01:02:03Z"), ("--review-at", "2030-01-01T00:00:00+16:00")):
            args = self.follow_options()
            args[args.index(option) + 1] = value
            call, _ = self.invoke(args, {}, False)
            call.assert_not_called()

    def test_unexpected_response_requires_readback_instead_of_automatic_retry(self):
        for response in ({}, {"version": 2}, {"version": 1, "follow_up": {"task_revision": 4, "owner_id": 9}}):
            call, error = self.invoke(self.follow_options(), response, False)
            self.assertEqual(call.call_count, 1)
            self.assertIn("execution-review", error)
