"""Single-PR rollout, permission checks and GitHub request boundaries."""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from gates import preflight
from github_api import API, GitHub, check_grants, token_permissions
from review_core import Stop
from reviewer import main, repositories
from test_controller import Remote
from test_evidence import BASE, HEAD, PR

TRIAL = {"number": 1, "base": BASE, "head": HEAD}


class TrialTests(unittest.TestCase):
    def setUp(self):
        self.remote = Remote()
        self.remote.repo.update(mode="dry_run", auth="app", trial=dict(TRIAL))
        self.remote.grants = token_permissions("review", True)
        self.report = {"number": 1, "target": "review"}
        self.addCleanup(self.assertEqual, self.remote.writes, [])

    def probe(self):
        check_grants(self.remote.repo, self.remote.grants, self.report)
        preflight(self.remote, self.report)

    def test_review_and_merge_require_separate_permissions(self):
        self.probe()
        self.assertEqual(self.report["head"], HEAD)
        self.report["target"] = "merge"
        with self.assertRaisesRegex(Stop, "权限"):
            self.probe()
        self.assertEqual(self.report["missing_permissions"], ["contents=write"])
        self.remote.grants["contents"] = "write"
        self.probe()
        self.assertFalse(self.report["queue_enabled"])
        self.remote.ci["conclusion"] = "failure"
        with self.assertRaisesRegex(Stop, "CI"):
            self.probe()

    def test_merge_ruleset_and_queue(self):
        self.report["target"] = "merge"
        self.remote.grants["contents"] = "write"
        self.remote.classic = None
        self.remote.graph.update(isMergeQueueEnabled=True)
        settings = {
            "required_approving_review_count": 1,
            "require_code_owner_review": False,
            "required_review_thread_resolution": True,
            "require_last_push_approval": False,
            "dismiss_stale_reviews_on_push": False,
        }
        self.remote.rules = [{"type": "merge_queue"}, {"type": "pull_request", "parameters": settings}]
        with self.assertRaisesRegex(Stop, "过期审批"):
            self.probe()
        settings["dismiss_stale_reviews_on_push"] = True
        self.probe()
        self.assertTrue(self.report["queue_enabled"])

    def test_preflight_rejects_unscoped_public_and_write_tokens(self):
        for change in ({"auth": "public"}, {"trial": None}, {"mode": "review"}):
            with patch.dict(self.remote.repo, change), self.assertRaises(Stop):
                self.probe()

    def test_missing_review_grants_and_pr_drift(self):
        self.remote.grants["checks"] = "read"
        with self.assertRaises(Stop):
            self.probe()
        self.assertEqual(self.report["missing_permissions"], ["checks=write"])
        self.remote.grants["checks"] = "write"

        def drift(*args):
            self.remote.pr["head"]["sha"] = "c" * 40
            return []

        with patch.object(self.remote, "pages", side_effect=drift), self.assertRaisesRegex(Stop, "试运行"):
            self.probe()

    def test_discovery_is_pinned_and_invalid_pins_cannot_expand_scope(self):
        api = object.__new__(GitHub)
        api.repo = self.remote.repo
        with patch.object(api, "pages") as listing:
            self.assertEqual(api.discover(), [1])
            listing.assert_not_called()
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "reviewer.toml"
            body = (ROOT / "assets/reviewer.toml.example").read_text()
            for trial in (
                "{}",
                "{number=1}",
                f'{{number=true, base="{BASE}", head="{HEAD}"}}',
                f'{{number=1, base="{BASE}", head="{BASE}"}}',
                f'{{number=1, base="{BASE}", head="abcd"}}',
                f'{{number=1, base="{BASE}", head="{HEAD}", extra=true}}',
            ):
                cfg.write_text(body + "\ntrial = " + trial + "\n")
                cfg.chmod(0o600)
                with self.assertRaises(Stop):
                    list(repositories(cfg))

    def test_cli_preflight_never_requests_write_or_calls_model(self):
        # Exercise the actual CLI, config, App identity checks, token request,
        # pagination and ledger. Only GitHub I/O and JWT signing are simulated.
        def send(token, url, method="GET", body=None):
            if url == API + "/app":
                return {"id": 123, "slug": "example"}, ""
            if url.endswith("/installation"):
                return {"app_id": 123, "id": 456, "permissions": self.remote.grants}, ""
            if method == "POST":
                self.assertEqual(url, API + "/app/installations/456/access_tokens")
                self.assertEqual(body["repository_ids"], [10])
                self.assertEqual(body["permissions"], token_permissions("dry_run", False))
                return {
                    "token": "fixture",
                    "permissions": body["permissions"],
                    "repositories": [{"id": 10}],
                }, ""
            self.assertEqual(method, "GET")
            if "/users/" in url:
                return {"id": 789, "type": "Bot"}, ""
            if url.endswith("/pulls/1"):
                return PR, ""
            if "/reviews?" in url:
                return [], ""
            if "/check-runs?" in url:
                return {"check_runs": [], "total_count": 0}, ""
            self.assertEqual(url, API + "/repos/org/app")
            return PR["base"]["repo"], ""

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.toml"
            body = (ROOT / "assets/reviewer.toml.example").read_text()
            cfg.write_text(
                body.replace("dry_run", "review")
                .replace("123456", "10")
                .replace("example-org/sample", "org/app")
                + f'\ntrial = {{number=1, base="{BASE}", head="{HEAD}"}}\n'
            )
            cfg.chmod(0o600)
            argv = [
                "reviewer",
                "--config",
                str(cfg),
                "preflight",
                "--repo",
                "org/app",
                "--number",
                "1",
                "--target",
                "review",
            ]
            output = io.StringIO()
            with (
                patch.object(sys, "argv", argv),
                patch("github_api.jwt", return_value="jwt"),
                patch("github_api.send", side_effect=send),
                patch("reviewer.Client") as client,
                redirect_stdout(output),
            ):
                self.assertEqual(main(), 0)
                client.assert_not_called()
            record = json.loads(output.getvalue())
            self.assertEqual((record["mode"], record["target"], record["head"]), ("dry_run", "review", HEAD))
            self.assertNotIn("fixture", output.getvalue())

    def test_missing_read_access_before_token_request(self):
        repo = dict(self.remote.repo, key="key", installation_id=3)
        grants = token_permissions("review", False)
        replies = [({"id": 30, "slug": "example"}, ""), ({"id": 3, "app_id": 30, "permissions": grants}, "")]
        with (
            patch("github_api.jwt", return_value="jwt"),
            patch("github_api.send", side_effect=replies) as send,
            self.assertRaisesRegex(Stop, "权限"),
        ):
            GitHub(repo, probe=self.report)
        self.assertEqual(send.call_count, 2)
        self.assertEqual(self.report["missing_permissions"], ["administration=read"])

    def test_conflict_and_human_objection_block_merge_preflight(self):
        self.report["target"] = "merge"
        self.remote.grants["contents"] = "write"
        self.remote.graph["mergeable"] = "CONFLICTING"
        with self.assertRaisesRegex(Stop, "冲突"):
            self.probe()
        self.remote.graph["mergeable"] = "MERGEABLE"
        self.remote.reviews = [{"state": "CHANGES_REQUESTED", "user": {"id": 101}}]
        with self.assertRaisesRegex(Stop, "否决"):
            self.probe()
