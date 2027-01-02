"""Offline fixtures including adaptations of the MIT tests in references/upstreams.md."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from github_api import API, GitHub, eligible, rebuild
from model_client import Client
from review_core import (
    Stop,
    clean,
    coverage,
    inspect_review,
    locations,
    remaining_comments,
)
from reviewer import repositories
from worker import command

BASE, HEAD = "a" * 40, "b" * 40
REPO = {
    "name": "org/app",
    "id": 10,
    "base_branch": "main",
    "bot_id": 20,
    "app_id": 30,
    "rules": [],
    "mode": "review",
    "model": "example",
    "engine": "codex",
    "image": "sha256:" + "1" * 64,
    "policy": "v1",
    "read_protection": True,
    "merge_method": "squash",
    "checks": {"ci": 7},
}
PR = {
    "id": 100,
    "number": 1,
    "state": "open",
    "draft": False,
    "merged": False,
    "merged_at": None,
    "user": {"id": 40},
    "head": {"sha": HEAD, "repo": {"id": 90}, "ref": "feature"},
    "base": {"ref": "main", "repo": {"id": 10, "full_name": "org/app"}, "sha": BASE},
    "changed_files": 1,
    "additions": 1,
    "deletions": 1,
}
FILE = {
    "filename": "b.py",
    "previous_filename": "a.py",
    "status": "renamed",
    "patch": "@@ -1 +1 @@\n-old\n+new",
    "changes": 2,
    "additions": 1,
    "deletions": 1,
}
FINDING = {
    "path": "b.py",
    "side": "RIGHT",
    "line": 1,
    "title": "重复记账",
    "severity": "P0",
    "suggestion": "按交易号去重",
    "evidence": "冲突时再次插入",
    "trigger": "请求重试",
    "impact": "余额增加两次",
}


def result(**changes):
    return dict(
        {
            "version": "v",
            "chunk_id": "review",
            "complete": True,
            "reviewed": ["file-0"],
            "missing": [],
            "findings": [],
            "rechecks": [],
        },
        **changes,
    )


class DiffTests(unittest.TestCase):
    def test_eof_literal_and_unicode(self):
        patch_text = "@@ -1,2 +1,2 @@\r\n context\n-old\n\\ No newline at end of file\n+\\ No newline at end of file\u2028\f"
        self.assertEqual(locations(patch_text, 1, 1), {("LEFT", 2), ("RIGHT", 2)})

    def test_multiple_hunks(self):
        text = "@@ -0,0 +1 @@\n+first\n@@ -3,2 +4 @@ body\n ctx\n-removed"
        self.assertEqual(locations(text, 1, 1), {("LEFT", 4), ("RIGHT", 1)})

    def test_malformed_and_partial(self):
        for text in (
            "@@@ -1 -1 +1 @@@\n-old\n+new",
            "@@ -1,2 +1 @@\n-old\n+new",
            "@@ -1 +2 @@\n-old\n+new",
            "-old\n+new",
            "",
            None,
            FILE["patch"] + "\n+oops",
        ):
            with self.subTest(text=text), self.assertRaises(Stop):
                locations(text, 1, 1)

    def test_rename_counts_and_binary(self):
        self.assertIn("b.py", coverage([FILE], PR))
        for files in (
            [],
            [dict(FILE, previous_filename=None)],
            [dict(FILE, patch=None)],
            [dict(FILE, changes=0)],
            [dict(FILE, filename="../bad")],
        ):
            with self.assertRaises(Stop):
                coverage(files, PR)

    def test_rebuild_text(self):
        self.assertIn(("LEFT", 1), locations(rebuild("old", "new\n"), 1, 1))
        self.assertEqual(locations(rebuild("", "add"), 1, 0), {("RIGHT", 1)})

    def test_matched_duplicates_removed_only_from_same_review(self):
        a = {"path": "b.py", "line": 1, "side": "RIGHT", "body": "A"}
        b = dict(a, body="B")
        posted = dict(a, user={"id": 20}, commit_id=HEAD, pull_request_review_id=4)
        self.assertEqual(remaining_comments([a, a, b], [posted], HEAD, 20, 4), [b])
        for variant in [dict(a, side="LEFT"), dict(a, line=5), dict(a, start_line=1), b, {}]:
            self.assertEqual(remaining_comments([variant], [posted], HEAD, 20, 4), [variant])
        for identity in ((HEAD, 30, 4), (BASE, 20, 4), (HEAD, 20, 6)):
            self.assertEqual(remaining_comments([a], [posted], *identity), [a])


class ModelTests(unittest.TestCase):
    def review(self, response):
        return inspect_review(lambda _: response, "v", [FILE], coverage([FILE], PR), {}, {})

    def test_reject_incomplete_or_untrusted(self):
        for response in (
            None,
            {},
            result(complete=False),
            result(chunk_id="other"),
            result(version="x"),
            result(reviewed=[]),
            result(reviewed=["file-0"] * 2),
            result(missing=["file-1"]),
            result(command="merge"),
            result(rechecks=[{}]),
        ):
            with self.subTest(response=response), self.assertRaises(Stop):
                self.review(response)
        self.assertEqual(self.review(result()), ({}, {}, {}))

    def test_reject_unverified_locations_and_unclassified(self):
        for bad in (
            {"side": "X"},
            {"path": "other"},
            {"line": True},
            {"line": 2},
            {"severity": "P3"},
            {"impact": ""},
            {"evidence": " "},
            {"event": "APPROVE"},
        ):
            with self.assertRaises(Stop):
                self.review(result(findings=[dict(FINDING, **bad)]))

    def test_model_budget_duplicates_and_timeout(self):
        client = Client({"max_bytes": 9000})
        for value in (b"", b"invalid", b'["x","{} trailing"]', json.dumps(["a", '{"k":1,"k":2}']).encode()):
            with patch.object(client, "invoke", return_value=value), self.assertRaises(Stop):
                client({})
        with patch.object(client, "invoke", side_effect=Stop("超时")) as invoke, self.assertRaises(Stop):
            client({})
        self.assertEqual(invoke.call_count, 1)
        with patch.object(client, "invoke") as invoke, self.assertRaises(Stop):
            client({"file": "x" * 9000})
        invoke.assert_not_called()

    def test_isolation_and_adapter_agreement(self):
        for engine in ("codex", "claude"):
            args = command(engine, "m", "{}", "http://gateway")
            self.assertIn("--bare" if engine == "claude" else "--ignore-user-config", args)
            self.assertIn("" if engine == "claude" else "shell_tool", args)
            client = Client({"engine": engine, "max_bytes": 20000})
            with patch.object(
                client, "invoke", return_value=json.dumps(["uuid", json.dumps(result())]).encode()
            ):
                self.assertEqual(self.review(client({})), ({}, {}, {}))
                self.assertEqual(client.sessions, ["uuid"])

    def test_refuse_non_internal_network(self):
        client = Client({"image": "sha", "network": "bridge"})
        with (
            patch(
                "model_client.docker",
                side_effect=[b'[{"Id":"sha","Config":{}}]', b'[{"Internal":false,"Containers":{}}]'],
            ),
            self.assertRaises(Stop),
        ):
            client.doctor()

    def test_redact(self):
        text = clean("hello @someone <tag> token=abcdefghi https://a")
        self.assertNotIn("@", text)
        self.assertNotIn("abcdefghi", text)
        self.assertNotIn("<", text)


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.api = object.__new__(GitHub)
        self.api.repo = dict(REPO)
        self.api.root = API + "/repos/org/app"
        self.api.token = "fixture"

    def test_discover_cross_fork_numeric_pagination_and_duplicates(self):
        link = '<https://api.github.com/repositories/10/pulls?page=2>; rel="next"'
        pages = [([PR], link), ([PR, dict(PR, id=101, number=2), dict(PR, id=102, draft=True)], "")]
        with patch("github_api.send", side_effect=pages):
            self.assertEqual(self.api.discover(), [1, 2])
        for change in (
            {"user": {"id": 20}},
            {"state": "closed"},
            {"merged": True},
            {"head": {"repo": None}},
            {"base": dict(PR["base"], ref="other")},
        ):
            self.assertFalse(eligible(REPO, dict(PR, **change)))

    def test_foreign_and_repeated_links(self):
        for url in [
            API + "/repositories/11/pulls",
            "https://example.invalid/",
            self.api.root + "/pulls?page=2",
        ]:
            with (
                patch("github_api.send", return_value=([PR], f'<{url}>; rel="next"')),
                self.assertRaises(Stop),
            ):
                self.api.discover()

    def test_evidence_fallback(self):
        with (
            patch.object(self.api, "pages", return_value=[dict(FILE, patch="@@ -1 +1 @@\n-old")]),
            patch.object(
                self.api,
                "get",
                return_value={"merge_base_commit": {"sha": BASE}, "base_commit": {"sha": BASE}},
            ),
            patch.object(self.api, "file", side_effect=["old", "new"]) as get,
        ):
            _, files, _, _ = self.api.evidence(PR)
            self.assertTrue(files[0]["rebuilt"])
            self.assertEqual(get.call_args_list[0].args, (BASE, "a.py"))

    def test_app_permissions_by_mode(self):
        for mode, merge in (("dry_run", False), ("review", False), ("merge", False), ("merge", True)):
            repo = dict(REPO, key="key", mode=mode, installation_id=3)

            def send(token, url, method="GET", body=None, *, mode=mode, merge=merge):
                if url == API + "/app":
                    return {"id": 30, "slug": "r"}, ""
                if url.endswith("/installation"):
                    return {"app_id": 30, "id": 3}, ""
                if method == "POST":
                    p = body["permissions"]
                    self.assertEqual(body["repository_ids"], [10])
                    self.assertEqual(p["contents"] == "write", merge)
                    self.assertEqual(p["checks"] == "write", mode != "dry_run" and not merge)
                    return {"token": "t", "permissions": p, "repositories": [{"id": 10}]}, ""
                if "/users/" in url:
                    return {"id": 20, "type": "Bot"}, ""
                return PR["base"]["repo"], ""

            with patch("github_api.send", side_effect=send), patch("github_api.jwt", return_value="jwt"):
                api = GitHub(repo, merge)
                if mode == "dry_run":
                    with self.assertRaises(Stop):
                        api.write("/check-runs", {})

    def test_config_rejects_broad_or_unsafe_options(self):
        example = Path(__file__).resolve().parents[1] / "assets/reviewer.toml.example"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config"
            path.write_text(example.read_text())
            path.chmod(0o600)
            self.assertEqual(next(repositories(path))["mode"], "dry_run")
            for text in (
                example.read_text().replace("dry_run", "merge"),
                example.read_text() + 'unknown="x"\n',
                example.read_text() * 2,
            ):
                path.write_text(text)
                with self.assertRaises(Stop):
                    list(repositories(path))
            path.chmod(0o644)
            with self.assertRaises(Stop):
                list(repositories(path))

    def test_public_read_only_ignores_personal_login(self):
        from github_api import send

        repo = dict(REPO, auth="public", mode="dry_run", bot_id=None, app_id=None)
        with patch(
            "github_api.send", return_value=(dict(PR["base"]["repo"], visibility="public"), "")
        ) as get:
            api = GitHub(repo)
            get.assert_called_once_with(None, API + "/repos/org/app")
            with self.assertRaises(Stop):
                api.write("/check-runs", {})
            with self.assertRaises(Stop):
                GitHub(repo, merge=True)
        with (
            patch("github_api.send", return_value=(dict(PR["base"]["repo"], visibility="private"), "")),
            self.assertRaises(Stop),
        ):
            GitHub(repo)
        with self.assertRaises(Stop):
            send(None, API + "/graphql", "POST", {})
        with patch("github_api.urllib.request.build_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value.read.return_value = b"{}"
            send(None, API + "/repos/org/app")
            request = opener.return_value.open.call_args.args[0]
            self.assertFalse(request.has_header("Authorization"))

    def test_public_config_rejects_credentials_and_write_modes(self):
        text = (Path(__file__).resolve().parents[1] / "assets/reviewer.toml.example").read_text()
        text = (
            "\n".join(
                line
                for line in text.splitlines()
                if not line.startswith(("key =", "app_id =", "installation_id =", "bot_id =", "auth ="))
            )
            + '\nauth = "public"\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "config"
            file.write_text(text)
            file.chmod(0o600)
            self.assertIsNone(next(repositories(file))["app_id"])
            for variant in (
                text + 'key = "test"\n',
                text.replace("dry_run", "review"),
                text.replace("false", "true"),
            ):
                file.write_text(variant)
                with self.assertRaises(Stop):
                    list(repositories(file))
