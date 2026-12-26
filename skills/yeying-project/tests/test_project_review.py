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

    def test_inbox_preserves_scope_filter_page_and_omits_raw_payloads(self):
        response = {"page": 2, "filter": "waiting", "items": [{
            "task": {"id": 12, "name": "交付", "project_id": 3, "delivery_gates": "private-value"},
            "automation": {"revision": 4, "policy": "private-value"}, "run": {"id": 5, "identity": "private-value"},
            "follow_up": {"next_action": "补测", "resume_when": "回归通过"}, "overdue": True,
        }], "versions": ["private-value"]}
        args = ["execution-inbox", "--project-id", "3", "--filter", "waiting", "--page", "2"]
        request, result = self.invoke(args, response)
        request.assert_called_once_with({}, "GET", "/api/project/execution/workbench",
                                        {"project_id": 3, "filter": "waiting", "page": 2})
        self.assertEqual(result["items"][0]["follow_up"]["next_action"], "补测")
        self.assertEqual(result["items"][0]["run"], {"id": 5})
        response["items"][0]["task"]["project_id"] = 4
        self.invoke(args, response, False)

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
