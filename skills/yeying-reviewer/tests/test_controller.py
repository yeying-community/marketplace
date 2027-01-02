"""Exercise the complete scheduler decision path without external writes."""

import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from controller import run_pr
from gates import ENQUEUE
from github_api import Rejected
from ledger import Ledger
from review_core import Stop, coverage, digest
from test_evidence import FILE, FINDING, HEAD, PR, REPO, result

BOT = {"id": 20, "login": "reviewer[bot]"}


class Remote:
    def __init__(self):
        self.repo = dict(REPO)
        self.pr = deepcopy(PR)
        self.reviews, self.checks, self.threads, self.writes = [], [], [], []
        self.ci = {
            "name": "ci",
            "head_sha": HEAD,
            "status": "completed",
            "conclusion": "success",
            "app": {"id": 7},
            "check_suite": {"id": 2},
            "id": 100,
            "external_id": "",
        }
        self.classic = {
            "requiresConversationResolution": False,
            "requiresStatusChecks": True,
            "requiresStrictStatusChecks": True,
            "requiresApprovingReviews": True,
            "requiresCodeOwnerReviews": False,
            "requiredStatusChecks": [{"context": "ci", "app": {"databaseId": 7}}],
        }
        self.graph = {
            "id": "node",
            "reviewDecision": "APPROVED",
            "mergeable": "MERGEABLE",
            "mergeStateStatus": "CLEAN",
            "isMergeQueueEnabled": False,
            "isInMergeQueue": False,
            "mergeQueueEntry": None,
        }
        self.timeout = None
        self.source = 10
        self.rules = []

    def identity(self):
        return {"allow_squash_merge": True}

    def pages(self, path, *args, **kwargs):
        if path.endswith("/reviews"):
            return self.reviews
        if path.endswith("/comments"):
            return self.reviews[int(path.split("/")[-2]) - 1]["comments"]
        if path.startswith("/rules"):
            return self.rules
        if "check-runs" in path:
            return [self.ci, *self.checks]
        if path.endswith("/statuses"):
            return []
        raise AssertionError(path)

    def get(self, path):
        if path == "/pulls/1":
            return deepcopy(self.pr)
        if path.startswith("/check-suites/"):
            return {
                "repository": {"id": self.source},
                "head_sha": HEAD,
                "app": {"id": 7 if path.endswith("/2") else 30},
            }
        raise AssertionError(path)

    def evidence(self, pr):
        return pr["base"]["sha"], [FILE], coverage([FILE], pr), {}

    def graphql(self, query, **variables):
        if query == ENQUEUE:
            self.writes.append(("queue", variables))
            entry = {"id": "q", "state": "QUEUED"}
            self.graph.update(isInMergeQueue=True, mergeQueueEntry=entry)
            return {"enqueuePullRequest": {"mergeQueueEntry": entry}}
        cursor = int(variables["after"] or 0)
        page = {
            "nodes": self.threads[cursor : cursor + 1],
            "pageInfo": {"hasNextPage": cursor + 1 < len(self.threads), "endCursor": str(cursor + 1)},
        }
        pr = dict(
            self.graph,
            headRefOid=self.pr["head"]["sha"],
            baseRefOid=self.pr["base"]["sha"],
            baseRef={"branchProtectionRule": self.classic},
            reviewThreads=page,
        )
        return {"repository": {"databaseId": 10, "pullRequest": pr}}

    def write(self, path, data, method="POST"):
        self.writes.append((path, data))
        if path.endswith("/reviews"):
            n = len(self.reviews) + 1
            state = "APPROVED" if data["event"] == "APPROVE" else "CHANGES_REQUESTED"
            comments = [
                dict(c, user=BOT, commit_id=data["commit_id"], pull_request_review_id=n)
                for c in data["comments"]
            ]
            response = dict(data, id=n, user=BOT, submitted_at="time", state=state, comments=comments)
            self.reviews.append(response)
        elif path == "/check-runs":
            response = dict(data, id=len(self.checks) + 1, app={"id": 30}, check_suite={"id": 1})
            self.checks.append(response)
        else:
            assert path == "/pulls/1/merge" and method == "PUT"
            response = {"merged": True, "sha": "c" * 40}
            self.pr.update(merged=True, merged_at="date", merge_commit_sha=response["sha"])
        if self.timeout == path:
            raise Stop("timeout")
        return response


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.ledger = Ledger(self.home)
        self.addCleanup(self.ledger.db.close)
        self.remote = Remote()
        self.findings = []
        self.calls = []
        self.verdict = "confirmed"
        self.sessions = ["native-session"]
        for mock in [
            patch(
                "controller.Client",
                return_value=Mock(side_effect=lambda prompt: self.respond(prompt), sessions=self.sessions),
            ),
            patch("controller.GitHub", return_value=self.remote),
        ]:
            mock.start()
            self.addCleanup(mock.stop)

    def respond(self, prompt):
        self.calls.append(prompt)
        return result(
            version=prompt["version"],
            chunk_id=prompt["chunk_id"],
            findings=deepcopy(self.findings) if prompt["chunk_id"] == "review" else [],
            rechecks=[
                {
                    "id": k,
                    "verdict": self.verdict,
                    "evidence": "已核实去重逻辑",
                    "counterexample": "检查过冲突分支",
                }
                for k in prompt["verify"]
            ],
        )

    def tick(self, mode="review", **kwargs):
        self.remote.repo["mode"] = mode
        self.report = {"number": 1}
        return run_pr(self.remote, self.ledger, self.report, **kwargs)

    def test_mixed_blocker_recheck_and_p2_summary(self):
        self.remote.classic["requiresConversationResolution"] = True
        self.findings = [FINDING, dict(FINDING, severity="P2", title="建议增加日志")]
        with patch("controller.reproduce", return_value={digest(FINDING): FINDING}):
            self.tick()
        self.assertEqual(self.report["event"], "REQUEST_CHANGES")
        self.assertEqual(self.report["conclusion"], "failure")
        self.assertEqual(len(self.remote.reviews[0]["comments"]), 1)
        self.assertIn(f"blob/{HEAD}/b.py#L1", self.remote.reviews[0]["body"])
        self.remote.pr["head"]["sha"] = "d" * 40
        self.findings = self.findings[1:]

        def fixed(prompt):
            reply = ControllerTests.respond(self, prompt)
            for c in reply["rechecks"]:
                if prompt["verify"][c["id"]]["severity"] == "P0":
                    c["verdict"] = "refuted"
            return reply

        with patch.object(self, "respond", side_effect=fixed):
            self.tick()
        self.assertEqual(len(self.calls[-1]["verify"]), 2)
        self.assertEqual(self.report["event"], "APPROVE")
        self.assertEqual(self.report["counts"]["P2"], 1)
        self.assertEqual(self.remote.reviews[-1]["comments"], [])

    def test_previous_unresolved_blocks_clean_run(self):
        self.findings = [FINDING]
        with patch("controller.reproduce", return_value={digest(FINDING): FINDING}):
            self.tick()
        self.remote.pr["base"]["sha"] = "f" * 40
        self.findings = []
        self.tick()
        self.assertEqual(self.report["event"], "PENDING")
        self.assertIn("旧阻断", next(iter(self.report["manual"].values()))["reason"])
        self.assertEqual(len(self.remote.reviews), 1)
        self.assertEqual(self.remote.checks[-1]["conclusion"], "action_required")

    def test_file_level_p1_preserves_severity(self):
        self.findings = [dict(FINDING, severity="P1", side="FILE", line=0)]
        f = self.findings[0]
        with patch("controller.reproduce", return_value={digest(f): f}):
            self.tick("merge")
        self.assertEqual(self.report["event"], "REQUEST_CHANGES")
        self.assertIn("P1", self.remote.reviews[0]["body"])
        self.assertFalse(self.remote.pr["merged"])

    def test_p2_inline_and_duplicate(self):
        self.findings = [dict(FINDING, severity="P2")] * 2
        self.tick()
        self.tick()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(len(self.remote.reviews), 1)
        self.assertEqual(len(self.remote.reviews[0]["comments"]), 1)
        self.assertEqual(self.report["event"], "APPROVE")

    def test_false_positive_refuted(self):
        self.findings = [FINDING]
        self.verdict = "refuted"
        self.tick()
        self.assertFalse(self.report["findings"])
        self.assertEqual(self.report["event"], "APPROVE")

    def test_uncertainty_never_approves(self):
        self.findings = [FINDING]
        self.verdict = "uncertain"
        for _ in range(2):
            self.tick("merge")
            self.assertEqual(self.report["event"], "PENDING")
            self.assertEqual(self.report["manual_count"], 1)
        self.assertEqual(len(self.remote.checks), 1)
        self.assertFalse(self.remote.reviews)

    def test_preview_not_reusable_for_writes(self):
        self.tick("dry_run")
        self.assertFalse(self.remote.writes)
        self.tick()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.remote.reviews[0]["commit_id"], HEAD)

    def test_head_race(self):
        def race(prompt):
            self.remote.pr["head"]["sha"] = "d" * 40
            return ControllerTests.respond(self, prompt)

        with patch.object(self, "respond", side_effect=race), self.assertRaises(Stop):
            self.tick("merge")
        self.assertFalse(self.remote.writes)

    def test_check_timeout_and_restart(self):
        self.remote.timeout = "/check-runs"
        with self.assertRaisesRegex(Stop, "timeout"):
            self.tick()
        self.ledger = Ledger(self.home)
        self.addCleanup(self.ledger.db.close)
        self.tick("dry_run", recover=True)
        self.tick()
        self.assertEqual(len(self.remote.writes), 2)

    def test_unconfirmed_write_never_repeated(self):
        self.remote.timeout = "/pulls/1/reviews"
        with self.assertRaises(Stop):
            self.tick()
        self.remote.reviews[0]["user"] = {"id": 999, "login": "pretender"}
        with self.assertRaisesRegex(Stop, "未确认"):
            self.tick()
        self.remote.reviews[0]["user"] = BOT
        self.tick()
        self.tick()
        self.assertEqual(len(self.remote.reviews), 1)
        self.assertEqual(len(self.remote.checks), 1)

    def test_mutual_exclusion(self):
        with self.ledger.lock(10, 1), self.assertRaisesRegex(Stop, "已有"):
            self.tick()

    def test_ci_retry_without_model_or_duplicate_review(self):
        self.remote.ci["conclusion"] = "failure"
        with self.assertRaisesRegex(Stop, "CI"):
            self.tick("merge")
        self.assertEqual(self.report["conclusion"], "success")
        self.remote.ci["conclusion"] = "success"
        self.tick("merge")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self.remote.writes), 3)
        self.assertEqual(self.remote.writes[-1][1]["sha"], HEAD)
        self.assertEqual(self.report["merge_sha"], "c" * 40)

    def test_merge_timeout_reconcile_closed(self):
        self.remote.timeout = "/pulls/1/merge"
        with self.assertRaises(Stop):
            self.tick("merge")
        self.tick("merge")
        self.assertEqual(self.report["merged_at"], "date")
        self.assertEqual(len(self.remote.writes), 3)

    def test_ci_fork_or_wrong_app(self):
        self.remote.source = 90
        with self.assertRaises(Stop):
            self.tick("merge")
        self.remote.source = 10
        self.remote.ci["app"]["id"] = 1
        with self.assertRaises(Stop):
            self.tick("merge")
        self.assertFalse(self.remote.pr["merged"])

    def test_human_veto_and_dismissal(self):
        self.tick()
        self.remote.reviews.append({"id": 2, "state": "CHANGES_REQUESTED", "user": {"id": 88}})
        with self.assertRaises(Stop):
            self.tick("merge")
        self.remote.reviews[0]["state"] = "DISMISSED"
        with self.assertRaises(Stop):
            self.tick("merge")
        self.assertFalse(self.remote.pr["merged"])

    def test_unresolved_later_thread(self):
        self.remote.threads = [
            {"id": 1, "isResolved": True},
            {"id": 2, "isResolved": False, "comments": {"nodes": [{"author": {"login": "maintainer"}}]}},
        ]
        with self.assertRaisesRegex(Stop, "讨论"):
            self.tick("merge")

    def test_no_strict_protection_or_conflict(self):
        self.remote.classic["requiresStrictStatusChecks"] = False
        with self.assertRaisesRegex(Stop, "严格"):
            self.tick("merge")
        self.remote.graph["mergeable"] = "CONFLICTING"
        with self.assertRaisesRegex(Stop, "冲突"):
            self.tick("merge")
        self.assertFalse(self.remote.pr["merged"])

    def test_queue_not_merged_until_remote_receipt(self):
        self.remote.graph.update(isMergeQueueEnabled=True)
        self.tick("merge")
        self.assertNotIn("merged_at", self.report)
        self.assertEqual(self.remote.writes[-1], ("queue", {"id": "node", "head": HEAD}))
        self.tick("merge")
        self.remote.pr.update(merged=True, merged_at="now", merge_commit_sha="1" * 40)
        self.tick("merge")
        self.assertEqual(len(self.remote.writes), 3)
        self.assertEqual(self.report["merged_at"], "now")

    def test_explicit_refusal_can_retry_after_permission_fixed(self):
        with (
            patch.object(self.remote, "write", side_effect=Rejected("HTTP 403")),
            self.assertRaises(Rejected),
        ):
            self.tick()
        self.assertEqual(self.ledger.pending(10), [])
        self.tick()
        self.assertEqual(len(self.remote.writes), 2)

    def test_untrusted_command_in_output_blocks_and_leaves_no_raw_material_in_audit(self):
        with (
            patch.object(self, "respond", return_value=result(command="gh pr merge")),
            self.assertRaises(Stop),
        ):
            self.tick("merge")
        self.assertEqual(self.remote.checks[0]["conclusion"], "action_required")
        log = self.ledger.log(REPO, "失败", self.report)
        self.assertNotIn("gh pr", log)
        self.assertNotIn("payload", log)
        self.assertEqual(self.remote.reviews, [])

    def test_approved_then_base_changes_never_merges_stale(self):
        def new_base(*args, **kwargs):
            self.remote.pr["base"]["sha"] = "e" * 40
            return self.remote

        with patch("controller.GitHub", side_effect=new_base), self.assertRaises(Stop):
            self.tick("merge")
        self.assertFalse(self.remote.pr["merged"])

    def test_branch_ruleset_additional_required_check(self):
        self.remote.rules = [
            {
                "type": "required_status_checks",
                "parameters": {
                    "strict_required_status_checks_policy": True,
                    "required_status_checks": [{"context": "extra", "integration_id": 88}],
                },
            }
        ]
        with self.assertRaisesRegex(Stop, "未授权"):
            self.tick("merge")

    def test_same_model_agreement_without_proof_is_not_an_approval_or_a_denial(self):
        self.findings = [FINDING, dict(FINDING, severity="P2")]
        for _ in range(2):
            self.tick("merge")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(len(self.remote.writes), 1)
        self.assertEqual(self.remote.checks[0]["conclusion"], "action_required")
        self.assertEqual(self.report["counts"], {"P0": 0, "P1": 0, "P2": 1})
        self.assertEqual(self.report["manual_count"], 1)
        self.assertFalse(self.remote.reviews)
        self.assertFalse(self.remote.pr["merged"])

    def test_independent_verifier_failure_never_falls_back(self):
        self.findings = [FINDING]
        self.remote.repo["verifier"] = {"engine": "claude", "model": "second"}
        primary = Mock(side_effect=self.respond, sessions=["first-session"])
        secondary = Mock(side_effect=Stop("未完成"), sessions=[])
        with (
            patch("controller.Client", side_effect=[primary, secondary]),
            self.assertRaisesRegex(Stop, "未完成"),
        ):
            self.tick("merge")
        self.assertEqual(primary.call_count, 1)
        self.assertEqual(secondary.call_count, 1)
        self.assertEqual(self.report["passes"][1]["engine"], "claude")
        self.assertFalse(self.remote.reviews)
        self.assertEqual(self.remote.checks[0]["conclusion"], "action_required")

    def test_verifier_change_invalidates_cache(self):
        self.findings = [dict(FINDING, severity="P2")]
        self.tick("dry_run")
        version = self.report["version"]
        self.remote.repo["verifier"] = {"engine": "claude", "model": "second"}
        self.tick("dry_run")
        self.assertNotEqual(self.report["version"], version)
        self.assertEqual(len(self.calls), 4)
        self.assertEqual([s["model"] for s in self.report["passes"]], ["example", "second"])

    def test_reproduced_rule_vs_model_disagreement_is_pending(self):
        self.verdict = "refuted"
        with patch("controller.reproduce", return_value={digest(FINDING): FINDING}):
            self.tick("merge")
        self.assertEqual(self.report["event"], "PENDING")
        self.assertFalse(self.remote.reviews)
        self.assertFalse(self.remote.pr["merged"])

    def test_public_poll_checks_live_version_without_collecting_identical_diff(self):
        self.tick("dry_run")
        with patch.object(self.remote, "evidence", wraps=self.remote.evidence) as collect:
            self.tick("dry_run")
            collect.assert_not_called()
            self.remote.pr["head"]["sha"] = "9" * 40
            self.tick("dry_run")
            self.assertEqual(collect.call_count, 1)
            self.remote.repo["policy"] = "another-policy"
            self.tick("dry_run")
            self.assertEqual(collect.call_count, 2)

    def test_missing_material_is_diagnosable_but_cannot_be_reused(self):
        def incomplete(prompt):
            return dict(
                ControllerTests.respond(self, prompt), complete=False, missing=["baseline token=secretvalue"]
            )

        with patch.object(self, "respond", side_effect=incomplete), self.assertRaises(Stop):
            self.tick("dry_run")
        version = self.report["version"]
        diagnostic = self.ledger.diagnostic(version)
        self.assertNotIn("secretvalue", diagnostic["missing"][0])
        self.assertIsNone(self.ledger.fetch(version))
        self.tick("dry_run")
        self.assertEqual(len(self.calls), 2)
