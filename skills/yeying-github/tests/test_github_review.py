from __future__ import annotations

import sys
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import github_review  # noqa: E402


class FakeResponse:
    def __init__(self, payload, link=None):
        import json

        self._raw = json.dumps(payload).encode("utf-8")
        self.headers = {"Link": link} if link else {}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def read(self):
        return self._raw


class GitHubReviewTests(unittest.TestCase):
    def test_api_request_uses_restricted_opener_and_hides_error_details(self):
        api = github_review.GitHubApi("private-token")
        opener = mock.Mock()
        opener.open.return_value = FakeResponse({"ok": True})
        with mock.patch.object(github_review.urllib.request, "build_opener", return_value=opener):
            payload, _ = api.request("https://api.github.com/repos/o/r")
        self.assertEqual(payload, {"ok": True})
        self.assertEqual(opener.open.call_args.args[0].get_header("Authorization"), "Bearer private-token")
        handler = github_review.RejectRedirects()
        with self.assertRaisesRegex(github_review.GitHubApiError, "redirect rejected"):
            handler.redirect_request(None, None, 302, "", {}, "https://other.example")
        opener.open.side_effect = github_review.urllib.error.HTTPError(
            "https://api.github.com/repos/o/r", 403, "private-token", {}, None
        )
        with mock.patch.object(github_review.urllib.request, "build_opener", return_value=opener):
            with self.assertRaises(github_review.GitHubApiError) as raised:
                api.get("/repos/o/r")
        self.assertNotIn("private-token", str(raised.exception))

    def test_review_comments_do_not_replace_an_existing_review_decision(self):
        for state, expected in (("APPROVED", "approved"), ("CHANGES_REQUESTED", "changes_requested")):
            reviews = [
                {"id": 1, "user": {"login": "maintainer"}, "state": state,
                 "commit_id": "head", "submitted_at": "2026-12-20T00:00:00Z"},
                {"id": 2, "user": {"login": "maintainer"}, "state": "COMMENTED",
                 "commit_id": "head", "submitted_at": "2026-12-21T00:00:00Z"},
            ]
            self.assertEqual(github_review.review_summary(reviews, "head")["status"], expected)
        reviews.append({"id": 3, "user": {"login": "maintainer"}, "state": "DISMISSED",
                        "commit_id": "head", "submitted_at": "2026-12-22T00:00:00Z"})
        self.assertEqual(github_review.review_summary(reviews, "head")["status"], "unknown")

    def test_pr_lifecycle_distinguishes_draft_closed_and_merge_requirements(self):
        base = {"state": "open", "draft": False, "mergeable": True, "mergeable_state": "clean"}
        self.assertEqual(github_review.pr_lifecycle_status(base), ("open", "ready"))
        self.assertEqual(github_review.pr_lifecycle_status({**base, "draft": True}), ("draft", "blocked"))
        self.assertEqual(github_review.pr_lifecycle_status({**base, "state": "closed"}), ("closed", "blocked"))
        self.assertEqual(github_review.pr_lifecycle_status({**base, "merged_at": "2026-12-21T00:00:00Z"}), ("merged", "blocked"))
        self.assertEqual(github_review.pr_lifecycle_status({**base, "mergeable_state": "blocked"}), ("open", "blocked"))
        self.assertEqual(github_review.pr_lifecycle_status({**base, "mergeable_state": "unknown"}), ("open", "unknown"))

    def test_graphql_missing_connection_is_incomplete(self):
        api = mock.Mock()
        api.graphql.return_value = {"repository": {"pullRequest": None}}
        with self.assertRaisesRegex(github_review.GitHubApiError, "incomplete connection"):
            github_review.fetch_review_threads(api, "owner", "repo", 1)

    def test_fix_commit_requires_an_exact_full_sha_length(self):
        for size in (39, 41, 63, 65):
            with self.subTest(size=size), self.assertRaisesRegex(RuntimeError, "full hexadecimal"):
                github_review.update_feedback_tracker("unused", "review:1", "actionable", "reason", "reviewer", "a" * size)

    def test_preflight_with_real_git_uses_merge_base_without_mutating_refs(self):
        import subprocess
        previous_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            def git(*args):
                return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True).stdout.decode().strip()
            git("init", "--initial-branch=main")
            git("config", "user.name", "Test Reviewer")
            git("config", "user.email", "reviewer@example.invalid")
            (root / "base.txt").write_text("base")
            git("add", ".")
            git("commit", "-m", "base")
            common = git("rev-parse", "HEAD")
            git("update-ref", "refs/remotes/origin/main", common)
            (root / "feature.bin").write_bytes(b"\x00feature\n")
            git("add", ".")
            git("commit", "-m", "feature")
            head = git("rev-parse", "HEAD")
            git("switch", "-c", "upstream-snapshot", common)
            (root / "upstream.txt").write_text("upstream only")
            git("add", ".")
            git("commit", "-m", "upstream")
            base = git("rev-parse", "HEAD")
            git("update-ref", "refs/remotes/upstream/main", base)
            git("switch", "main")
            git("remote", "add", "origin", "https://github.com/contributor/repo.git")
            git("remote", "add", "upstream", "https://github.com/community/repo.git")
            before = git("show-ref")
            try:
                os.chdir(root)
                with mock.patch.object(github_review, "remote_branch_sha", side_effect=[base, common, base]):
                    report = github_review.preflight_report()
            finally:
                os.chdir(previous_cwd)
            self.assertEqual(report["preflight_status"], "evidence_ready")
            self.assertEqual(report["merge_base_sha"], common)
            self.assertEqual(report["diff_base_sha"], common)
            self.assertEqual([item["path"] for item in report["changed_files"]], ["feature.bin"])
            self.assertEqual([item["sha"] for item in report["commits"]], [head])
            self.assertEqual(before, git("show-ref"))
            self.assertEqual(git("status", "--porcelain"), "")

    def test_next_page_url_finds_next_relation(self):
        self.assertEqual(
            github_review.next_page_url(
                '<https://api.github.com/repos/o/r/issues?page=2>; rel="next", '
                '<https://api.github.com/repos/o/r/issues?page=4>; rel="last"'
            ),
            "https://api.github.com/repos/o/r/issues?page=2",
        )
        self.assertIsNone(github_review.next_page_url(None))

    def test_pages_follows_link_header_until_complete(self):
        api = github_review.GitHubApi("secret")
        first = "https://api.github.com/repos/o/r/issues?per_page=100"
        second = "https://api.github.com/repos/o/r/issues?per_page=100&page=2"
        with mock.patch.object(
            api,
            "request",
            side_effect=[
                ([{"id": 1}], f'<{second}>; rel="next"'),
                ([{"id": 2}], None),
            ],
        ) as request:
            self.assertEqual(api.pages("/repos/o/r/issues?per_page=100"), [{"id": 1}, {"id": 2}])
        self.assertEqual([call.args[0] for call in request.call_args_list], [first, second])

    def test_pages_reads_collection_from_check_runs_response_object(self):
        api = github_review.GitHubApi("secret")
        with mock.patch.object(
            api,
            "request",
            return_value=({"total_count": 1, "check_runs": [{"name": "unit"}]}, None),
        ):
            self.assertEqual(
                api.pages("/repos/o/r/commits/sha/check-runs", collection_key="check_runs"),
                [{"name": "unit"}],
            )

    def test_pages_rejects_external_pagination_url(self):
        api = github_review.GitHubApi("secret")
        with mock.patch.object(
            api,
            "request",
            return_value=([{"id": 1}], '<https://attacker.example/page>; rel="next"'),
        ):
            with self.assertRaisesRegex(github_review.GitHubApiError, "outside api.github.com"):
                api.pages("/repos/o/r/issues")

    def test_api_url_rejects_nonstandard_port(self):
        with self.assertRaisesRegex(github_review.GitHubApiError, "outside api.github.com"):
            github_review.validate_api_url("https://api.github.com:8443/repos/o/r/issues")

    def test_remote_repository_rejects_path_or_query_injection(self):
        for value in (
            "https://github.com/owner/repo?x=1",
            "git@github.com:owner/repo/other.git",
        ):
            with self.subTest(value=value), mock.patch.object(
                github_review, "git_text", return_value=value
            ):
                with self.assertRaisesRegex(RuntimeError, "Unsupported GitHub remote"):
                    github_review.remote_repository("upstream")

    def test_redacts_common_tokens_and_truncates_long_comments(self):
        body = "token=abcdefghijklmno github_pat_abcdefghijklmnopqrstuvwxyz123456"
        redacted, changed = github_review.redact_text(body)
        self.assertTrue(changed)
        self.assertNotIn("abcdefghijklmno", redacted)
        self.assertNotIn("github_pat_", redacted)
        long, truncated = github_review.redact_text("x" * (github_review.MAX_COMMENT_CHARS + 1))
        self.assertTrue(truncated)
        self.assertTrue(long.endswith("[TRUNCATED]"))

    def test_review_summary_does_not_count_old_head_as_current(self):
        summary = github_review.review_summary(
            [
                {
                    "user": {"login": "reviewer"},
                    "state": "CHANGES_REQUESTED",
                    "submitted_at": "2026-12-01T00:00:00Z",
                    "commit_id": "old-head",
                }
            ],
            "new-head",
        )
        self.assertEqual(summary["status"], "unknown")
        self.assertEqual(summary["stale_or_unassociated_review_count"], 1)

    def test_latest_current_head_changes_requested_is_reported(self):
        summary = github_review.review_summary(
            [
                {
                    "id": 10,
                    "user": {"login": "reviewer"},
                    "state": "APPROVED",
                    "submitted_at": "2026-12-01T00:00:00Z",
                    "commit_id": "head",
                },
                {
                    "id": 11,
                    "user": {"login": "reviewer"},
                    "state": "CHANGES_REQUESTED",
                    "submitted_at": "2026-12-02T00:00:00Z",
                    "commit_id": "head",
                },
            ],
            "head",
        )
        self.assertEqual(summary["status"], "changes_requested")
        self.assertEqual(summary["current_head_review_count"], 1)

    def test_check_summary_preserves_unknown_required_policy(self):
        summary = github_review.check_summary(
            [{"name": "unit", "status": "completed", "conclusion": "success", "head_sha": "head"}],
            [],
            [],
        )
        self.assertEqual(summary["status"], "passed")
        self.assertEqual(summary["basis"], "observed_checks_only")
        self.assertEqual(summary["required_policy_status"], "unknown")

    def test_check_summary_distinguishes_failure_pending_and_partial(self):
        self.assertEqual(
            github_review.check_summary(
                [{"name": "unit", "status": "completed", "conclusion": "failure"}], [], []
            )["status"],
            "failed",
        )
        self.assertEqual(
            github_review.check_summary(
                [{"name": "unit", "status": "in_progress"}], [], []
            )["status"],
            "pending",
        )
        self.assertEqual(github_review.check_summary([], [], ["403"])["status"], "partial")
        self.assertEqual(github_review.check_summary([], [], [])["status"], "unknown")

    def test_check_summary_uses_latest_context_and_does_not_count_skips_as_passed(self):
        summary = github_review.check_summary(
            [
                {
                    "name": "unit",
                    "status": "completed",
                    "conclusion": "failure",
                    "started_at": "2026-12-20T10:00:00Z",
                    "app": {"id": 1},
                },
                {
                    "name": "unit",
                    "status": "completed",
                    "conclusion": "success",
                    "started_at": "2026-12-20T11:00:00Z",
                    "app": {"id": 1},
                },
            ],
            [
                {"context": "lint", "state": "success", "updated_at": "2026-12-20T11:00:00Z"},
                {"context": "lint", "state": "failure", "updated_at": "2026-12-20T10:00:00Z"},
            ],
            [],
        )
        self.assertEqual(summary["status"], "passed")
        self.assertEqual([item["effective"] for item in summary["check_runs"]], [False, True])
        self.assertEqual([item["effective"] for item in summary["commit_statuses"]], [True, False])

        for conclusion in ("skipped", "neutral"):
            self.assertEqual(
                github_review.check_summary(
                    [{"name": "optional", "status": "completed", "conclusion": conclusion}], [], []
                )["status"],
                "unknown",
            )

        self.assertEqual(
            github_review.check_summary(
                [], [{"context": "lint", "state": "success"}], []
            )["status"],
            "passed",
        )

    def test_newer_queued_check_replaces_an_older_success_without_a_start_time(self):
        summary = github_review.check_summary([
            {"id": 101, "name": "unit", "status": "completed", "conclusion": "success", "started_at": "2026-12-20T00:00:00Z"},
            {"id": 102, "name": "unit", "status": "queued", "started_at": None},
        ], [], [])
        self.assertEqual(summary["status"], "pending")
        self.assertEqual([item["effective"] for item in summary["check_runs"]], [False, True])

    def test_same_check_name_in_fork_and_upstream_remains_independent(self):
        summary = github_review.check_summary(
            [
                {
                    "name": "check",
                    "status": "completed",
                    "conclusion": "failure",
                    "started_at": "2026-12-22T10:00:00Z",
                    "app": {"id": 1},
                    "source_repository": "liuppx/marketplace",
                },
                {
                    "name": "check",
                    "status": "completed",
                    "conclusion": "success",
                    "started_at": "2026-12-22T11:00:00Z",
                    "app": {"id": 1},
                    "source_repository": "yeying-community/marketplace",
                },
            ],
            [
                {
                    "context": "ci/build",
                    "state": "failure",
                    "updated_at": "2026-12-22T10:00:00Z",
                    "source_repository": "liuppx/marketplace",
                },
                {
                    "context": "ci/build",
                    "state": "success",
                    "updated_at": "2026-12-22T11:00:00Z",
                    "source_repository": "yeying-community/marketplace",
                },
            ],
            [],
        )
        self.assertEqual(summary["status"], "failed")
        self.assertEqual([item["effective"] for item in summary["check_runs"]], [True, True])
        self.assertEqual([item["effective"] for item in summary["commit_statuses"]], [True, True])

    def test_preflight_report_binds_current_diff_and_blocks_dirty_or_stale_input(self):
        head = "a" * 40
        base = "b" * 40
        merge_base = "d" * 40
        origin = "c" * 40
        diff_args = []

        def text(*args):
            mapping = {
                ("rev-parse", "--show-toplevel"): "/work/repo",
                ("branch", "--show-current"): "main",
                ("rev-parse", "HEAD^{commit}"): head,
                ("status", "--porcelain=v1", "--untracked-files=all"): "",
                ("rev-parse", "--verify", "refs/remotes/upstream/main^{commit}"): base,
                ("merge-base", base, head): merge_base,
                ("rev-parse", "--verify", "refs/remotes/origin/main^{commit}"): origin,
                ("rev-list", "--left-right", "--count", f"{origin}...{head}"): "0 1",
            }
            return mapping[args]

        def binary(*args):
            diff_args.append(args)
            if "--name-status" in args:
                return b"M\0README.md\0"
            if args[:2] == ("log", "--reverse"):
                return f"{head}\x00docs: update readme\x00A. Author\x002026-12-20T00:00:00Z\n".encode()
            return b"diff content\n"

        with mock.patch.object(github_review, "git_text", side_effect=text), mock.patch.object(
            github_review, "git_bytes", side_effect=binary
        ), mock.patch.object(
            github_review,
            "remote_repository",
            side_effect=["liuppx/marketplace", "yeying-community/marketplace"],
        ), mock.patch.object(github_review, "remote_branch_sha", side_effect=[base, origin, base]):
            report = github_review.preflight_report()
        self.assertEqual(report["preflight_status"], "evidence_ready")
        self.assertEqual(report["evidence_status"], "current")
        self.assertEqual(report["code_review_status"], "not_assessed")
        self.assertEqual(report["diff_base_sha"], merge_base)
        self.assertIn(merge_base, diff_args[0])
        self.assertEqual(report["diff_sha256"], __import__("hashlib").sha256(b"diff content\n").hexdigest())

        with mock.patch.object(github_review, "git_text", side_effect=lambda *args: " M dirty.py" if args[0] == "status" else text(*args)), mock.patch.object(
            github_review, "git_bytes", side_effect=binary
        ), mock.patch.object(
            github_review,
            "remote_repository",
            side_effect=["liuppx/marketplace", "yeying-community/marketplace"],
        ), mock.patch.object(github_review, "remote_branch_sha", side_effect=[base, origin, base]):
            dirty = github_review.preflight_report()
        self.assertEqual(dirty["preflight_status"], "blocked")
        self.assertEqual(dirty["evidence_status"], "current")
        self.assertFalse(dirty["working_tree"]["clean"])

        with mock.patch.object(github_review, "git_text", side_effect=text), mock.patch.object(
            github_review, "git_bytes", side_effect=binary
        ), mock.patch.object(
            github_review,
            "remote_repository",
            side_effect=["liuppx/marketplace", "yeying-community/marketplace"],
        ), mock.patch.object(github_review, "remote_branch_sha", side_effect=["d" * 40, origin, "d" * 40]):
            stale = github_review.preflight_report()
        self.assertEqual(stale["preflight_status"], "blocked")
        self.assertEqual(stale["evidence_status"], "stale")

    def test_safe_comment_redacts_secret_and_keeps_review_location(self):
        comment = github_review.safe_comment(
            {
                "id": 7,
                "body": "Please rotate token=abcdefghijklmno",
                "path": "src/main.py",
                "line": 12,
                "user": {"login": "reviewer"},
                "commit_id": "abc",
            }
        )
        self.assertEqual(comment["author"], "reviewer")
        self.assertEqual(comment["path"], "src/main.py")
        self.assertEqual(comment["line"], 12)
        self.assertEqual(comment["commit_sha"], "abc")
        self.assertNotIn("abcdefghijklmno", comment["body"])
        self.assertTrue(comment["body_sanitized"])

    def test_review_thread_pagination_includes_all_thread_comments(self):
        class ThreadApi:
            def __init__(self):
                self.calls = []

            def graphql(self, query, variables):
                self.calls.append((query, variables))
                if "reviewThreads(first:100" in query and variables["after"] is None:
                    return {
                        "repository": {
                            "pullRequest": {
                                "reviewThreads": {
                                    "pageInfo": {"hasNextPage": True, "endCursor": "thread-cursor-1"},
                                    "nodes": [
                                        {
                                            "id": "thread-1",
                                            "isResolved": False,
                                            "isOutdated": False,
                                            "path": "src/main.py",
                                            "line": 12,
                                            "startLine": None,
                                            "comments": {
                                                "pageInfo": {"hasNextPage": True, "endCursor": "comment-cursor-1"},
                                                "nodes": [{"databaseId": 1, "body": "first", "author": {"login": "a"}}],
                                            },
                                        }
                                    ],
                                }
                            }
                        }
                    }
                if "node(id:$id)" in query:
                    return {
                        "node": {
                            "comments": {
                                "pageInfo": {"hasNextPage": False, "endCursor": "comment-cursor-2"},
                                "nodes": [{"databaseId": 2, "body": "second", "author": {"login": "b"}}],
                            }
                        }
                    }
                return {
                    "repository": {
                        "pullRequest": {
                            "reviewThreads": {
                                "pageInfo": {"hasNextPage": False, "endCursor": "thread-cursor-2"},
                                "nodes": [
                                    {
                                        "id": "thread-2",
                                        "isResolved": True,
                                        "isOutdated": True,
                                        "path": "src/old.py",
                                        "line": None,
                                        "startLine": None,
                                        "comments": {
                                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                                            "nodes": [{"databaseId": 3, "body": "resolved", "author": {"login": "c"}}],
                                        },
                                    }
                                ],
                            }
                        }
                    }
                }

        api = ThreadApi()
        threads = github_review.fetch_review_threads(api, "yeying-community", "marketplace", 5)
        self.assertEqual(len(threads), 2)
        self.assertEqual([item["id"] for item in threads[0]["comments"]], [1, 2])
        self.assertTrue(threads[1]["resolved"])
        self.assertTrue(threads[1]["outdated"])
        self.assertEqual(len(api.calls), 3)

    def test_pr_status_report_binds_feedback_and_checks_to_pr_head(self):
        head_sha = "f" * 40

        class Api:
            def get(self, path):
                self.get_path = path
                return {
                    "number": 5,
                    "html_url": "https://github.com/yeying-community/marketplace/pull/5",
                    "title": "feature",
                    "state": "open",
                    "draft": False,
                    "merged_at": None,
                    "updated_at": "2026-12-21T00:00:00Z",
                    "mergeable": True,
                    "mergeable_state": "clean",
                    "head": {
                        "ref": "main",
                        "sha": head_sha,
                        "repo": {"full_name": "liuppx/marketplace"},
                    },
                    "base": {
                        "ref": "main",
                        "sha": "e" * 40,
                        "repo": {"full_name": "yeying-community/marketplace"},
                    },
                }

            def pages(self, path, *, collection_key=None):
                if path.endswith("/reviews?per_page=100"):
                    return [
                        {
                            "id": 1,
                            "user": {"login": "maintainer"},
                            "state": "APPROVED",
                            "submitted_at": "2026-12-20T00:00:00Z",
                            "commit_id": head_sha,
                            "body": "Looks good",
                            "html_url": "https://github.com/yeying-community/marketplace/pull/5#pullrequestreview-1",
                        }
                    ]
                if path.endswith("/comments?per_page=100") and "/pulls/5/comments" in path:
                    return [
                        {
                            "id": 10,
                            "user": {"login": "reviewer"},
                            "body": "Please fix this line",
                            "path": "src/main.py",
                            "line": 12,
                            "commit_id": head_sha,
                            "html_url": "https://github.com/yeying-community/marketplace/pull/5#discussion_r10",
                        }
                    ]
                if path.endswith("/comments?per_page=100"):
                    return []
                if path.endswith("/check-runs?per_page=100"):
                    return [{"name": "unit", "status": "completed", "conclusion": "success", "head_sha": head_sha}]
                if path.endswith("/statuses?per_page=100"):
                    return []
                raise AssertionError(path)

            def graphql(self, _query, _variables):
                return {
                    "repository": {
                        "pullRequest": {
                            "reviewThreads": {
                                "pageInfo": {"hasNextPage": False, "endCursor": None},
                                "nodes": [
                                    {
                                        "id": "thread-1",
                                        "isResolved": False,
                                        "isOutdated": False,
                                        "path": "src/main.py",
                                        "line": 12,
                                        "startLine": None,
                                        "comments": {
                                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                                            "nodes": [
                                                {
                                                    "databaseId": 10,
                                                    "body": "Please fix this line",
                                                    "url": "https://github.com/yeying-community/marketplace/pull/5#discussion_r10",
                                                    "author": {"login": "reviewer"},
                                                    "createdAt": "2026-12-20T00:00:00Z",
                                                    "updatedAt": "2026-12-20T00:00:00Z",
                                                    "commit": {"oid": head_sha},
                                                    "originalCommit": {"oid": head_sha},
                                                }
                                            ],
                                        },
                                    }
                                ],
                            }
                        }
                    }
                }

        with mock.patch.object(
            github_review,
            "remote_repository",
            side_effect=["liuppx/marketplace", "yeying-community/marketplace"],
        ), mock.patch.object(github_review, "load", return_value=mock.Mock(resolve=mock.Mock(return_value=object()))), mock.patch.object(
            github_review, "credentials_for", return_value=mock.Mock(pull_request_token="test-token")
        ), mock.patch.object(github_review, "GitHubApi", return_value=Api()):
            report = github_review.pr_status_report(None, 5)
        self.assertEqual(report["pr"]["head"]["sha"], head_sha)
        self.assertEqual(report["review_status"], "approved")
        self.assertEqual(report["check_status"], "passed")
        self.assertEqual(report["mergeability"], "ready")
        self.assertEqual(report["feedback_status"], "needs_triage")
        self.assertEqual(report["untriaged_feedback_count"], 2)
        self.assertEqual(report["review_comments"][0]["state"], "untriaged")
        self.assertEqual(report["review_threads"][0]["comments"][0]["original_commit_sha"], head_sha)

    def test_pr_status_report_marks_a_moving_pr_snapshot_stale(self):
        class MovingApi:
            def __init__(self):
                self.calls = 0

            def get(self, _path):
                self.calls += 1
                sha = "a" * 40 if self.calls == 1 else "b" * 40
                return {
                    "number": 9,
                    "html_url": "https://github.com/yeying-community/marketplace/pull/9",
                    "title": "moving",
                    "state": "open",
                    "draft": False,
                    "merged_at": None,
                    "updated_at": "2026-12-21T00:00:00Z" if self.calls == 1 else "2026-12-21T00:00:01Z",
                    "mergeable": None,
                    "mergeable_state": "unknown",
                    "head": {"ref": "main", "sha": sha, "repo": {"full_name": "liuppx/marketplace"}},
                    "base": {"ref": "main", "sha": "c" * 40, "repo": {"full_name": "yeying-community/marketplace"}},
                }

            def pages(self, _path, *, collection_key=None):
                return []

            def graphql(self, _query, _variables):
                return {
                    "repository": {
                        "pullRequest": {
                            "reviewThreads": {
                                "pageInfo": {"hasNextPage": False, "endCursor": None},
                                "nodes": [],
                            }
                        }
                    }
                }

        with mock.patch.object(
            github_review,
            "remote_repository",
            side_effect=["liuppx/marketplace", "yeying-community/marketplace"],
        ), mock.patch.object(github_review, "load", return_value=mock.Mock(resolve=mock.Mock(return_value=object()))), mock.patch.object(
            github_review, "credentials_for", return_value=mock.Mock(pull_request_token="test-token")
        ), mock.patch.object(github_review, "GitHubApi", return_value=MovingApi()):
            report = github_review.pr_status_report(None, 9)
        self.assertEqual(report["evidence_status"], "stale")
        self.assertEqual(report["fetch_errors"][-1]["section"], "pr_snapshot")

    def test_feedback_tracker_sync_and_update_are_local_audited_and_private(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report_path = root / "pr-status.json"
            state_path = root / "review-feedback.json"
            report = {
                "kind": "pr_status",
                "pr_status": "open",
                "evidence_status": "current",
                "checked_at": "2026-12-21T00:00:00Z",
                "fetch_errors": [],
                "feedback_status": "needs_triage",
                "repository": {"origin": "liuppx/marketplace", "upstream": "yeying-community/marketplace"},
                "pr": {
                    "number": 17,
                    "url": "https://github.com/yeying-community/marketplace/pull/17",
                    "head": {"sha": "a" * 40},
                    "base": {"sha": "b" * 40},
                },
                "reviews": [
                    {
                        "id": 100,
                        "author": "maintainer",
                        "state": "CHANGES_REQUESTED",
                        "body": "Check retry behavior",
                        "url": "https://github.com/yeying-community/marketplace/pull/17#review-100",
                        "commit_sha": "a" * 40,
                    }
                ],
                "review_comments": [
                    {
                        "id": 200,
                        "author": "maintainer",
                        "body": "Handle this branch",
                        "url": "https://github.com/yeying-community/marketplace/pull/17#discussion-200",
                        "commit_sha": "a" * 40,
                        "path": "src/retry.py",
                        "line": 12,
                        "state": "untriaged",
                    }
                ],
                "issue_comments": [],
                "review_threads": [
                    {
                        "id": "thread-200",
                        "resolved": False,
                        "outdated": False,
                        "path": "src/retry.py",
                        "line": 12,
                        "comments": [{"id": 200}],
                    }
                ],
            }
            report_path.write_text(json.dumps(report), encoding="utf-8")
            tracker = github_review.sync_feedback_tracker(str(report_path), str(state_path))
            self.assertEqual(len(tracker["items"]), 2)
            self.assertEqual(tracker["items"]["review:100"]["status"], "untriaged")
            self.assertEqual(tracker["items"]["review_comment:200"]["thread_id"], "thread-200")
            self.assertEqual(os.stat(state_path).st_mode & 0o777, 0o600)

            sha = "c" * 40
            updated = github_review.update_feedback_tracker(
                str(state_path),
                "review_comment:200",
                "addressed_pending_review",
                "Added branch coverage in the linked fix commit.",
                "reviewer",
                sha,
            )
            self.assertEqual(updated["items"]["review_comment:200"]["status"], "addressed_pending_review")
            self.assertEqual(updated["items"]["review_comment:200"]["fix_commit_sha"], sha)
            self.assertEqual(updated["items"]["review_comment:200"]["history"][-1]["head_sha"], "a" * 40)

            report["checked_at"] = "2026-12-21T00:01:00Z"
            report["review_threads"][0]["resolved"] = True
            report_path.write_text(json.dumps(report), encoding="utf-8")
            synced = github_review.sync_feedback_tracker(str(report_path), str(state_path))
            self.assertEqual(synced["items"]["review_comment:200"]["status"], "resolved")
            self.assertEqual(synced["items"]["review_comment:200"]["status_source"], "github_thread")

            report["checked_at"] = "2026-12-21T00:02:00Z"
            report["pr"]["head"]["sha"] = "d" * 40
            report["review_threads"][0]["resolved"] = False
            report_path.write_text(json.dumps(report), encoding="utf-8")
            reopened = github_review.sync_feedback_tracker(str(report_path), str(state_path))
            self.assertEqual(reopened["items"]["review_comment:200"]["status"], "untriaged")
            self.assertEqual(reopened["items"]["review_comment:200"]["history"][-1]["reason"], "GitHub review thread is open again.")
            github_review.update_feedback_tracker(str(state_path), "review_comment:200", "actionable", "Needs a fix", "reviewer", None)
            preserved = github_review.sync_feedback_tracker(str(report_path), str(state_path))
            self.assertEqual(preserved["items"]["review_comment:200"]["status"], "actionable")
            report["checked_at"] = "2026-12-21T00:01:00Z"
            report_path.write_text(json.dumps(report), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "older than"):
                github_review.sync_feedback_tracker(str(report_path), str(state_path))

    def test_feedback_tracker_rejects_stale_reports_and_requires_fix_commit(self):
        with tempfile.TemporaryDirectory() as directory:
            report_path = Path(directory) / "pr-status.json"
            report_path.write_text(json.dumps({"kind": "pr_status", "evidence_status": "stale"}), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "complete, current"):
                github_review.sync_feedback_tracker(str(report_path), str(Path(directory) / "state.json"))
            with self.assertRaisesRegex(RuntimeError, "requires --fix-commit"):
                github_review.update_feedback_tracker(
                    str(Path(directory) / "missing.json"),
                    "review_comment:1",
                    "addressed_pending_review",
                    "fix pending",
                    "reviewer",
                    None,
                )


if __name__ == "__main__":
    unittest.main()
