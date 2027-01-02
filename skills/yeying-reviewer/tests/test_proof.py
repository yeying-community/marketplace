"""Regression evidence for two false alarms from the first production preview."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from review_core import Stop, locations


class ReproductionTests(unittest.TestCase):
    def test_doctor_inherits_version_stdout(self):
        # Execute only the installed worker, never a script or command supplied by a PR.
        with tempfile.TemporaryDirectory() as tmp:
            tool = Path(tmp) / "codex"
            tool.write_text('#!/bin/sh\n[ "$1" = --version ] && echo codex-cli-fixture\n')
            tool.chmod(0o700)
            code = (
                (ROOT / "scripts/worker.py")
                .read_text()
                .replace('"/usr/local/bin:/usr/bin:/bin"', json.dumps(tmp))
            )
            result = subprocess.run(
                [sys.executable, "-I", "-c", code, "codex", "test", "unused"],
                cwd=tmp,
                input=b"{}",
                capture_output=True,
                check=True,
                timeout=10,
            )
            self.assertEqual(result.stdout.strip(), b"codex-cli-fixture")

    def test_accumulated_offset_net_add_and_delete(self):
        patch = "@@ -1,0 +2,2 @@\n+first\n+second\n@@ -10,1 +12,1 @@\n-old\n+new"
        points = locations(patch, 3, 1)
        self.assertEqual(points, {("RIGHT", 2), ("RIGHT", 3), ("LEFT", 10), ("RIGHT", 12)})
        with self.assertRaises(Stop):
            locations(patch.replace("+12", "+13"), 3, 1)
        self.assertIn(("RIGHT", 8), locations("@@ -2,2 +1,0 @@\n-a\n-b\n@@ -10 +8 @@\n-c\n+d", 1, 3))

    def test_unproven_claims_never_request_changes(self):
        from review_core import coverage, inspect_review
        from test_evidence import FILE, FINDING, PR, result

        def call(prompt):
            return result(
                chunk_id=prompt["chunk_id"],
                findings=[FINDING.copy()] if prompt["chunk_id"] == "review" else [],
                rechecks=[
                    {
                        "id": k,
                        "verdict": "confirmed",
                        "evidence": "同意模型判断",
                        "counterexample": "未获取外部回执",
                    }
                    for k in prompt["verify"]
                ],
            )

        accepted, _, manual = inspect_review(call, "v", [FILE], coverage([FILE], PR), {}, {})
        self.assertFalse(accepted)
        self.assertEqual(len(manual), 1)


class ContractTests(unittest.TestCase):
    def run_check(self, before, after, path="policy.json", **change):
        from contracts import reproduce

        api = Mock()
        api.repo = {
            "contracts": [{"path": path, "key": ["transfer", "double"], "equals": False, "severity": "P0"}]
        }
        api.file.side_effect = [before, after]
        result = reproduce(
            api,
            {"ancestor": "a" * 40, "head": "b" * 40},
            [{"filename": path, "status": "modified", **change}],
        )
        self.assertEqual(api.file.call_args_list[0].args, ("a" * 40, path))
        return result

    def test_exact_version_and_type(self):
        base = '{"transfer":{"double":false}}'
        self.assertFalse(self.run_check(base, base))
        self.assertFalse(self.run_check("{}", "{}"))
        for modified in ('{"transfer":{"double":true}}', '{"transfer":{"double":0}}', "{}"):
            finding = next(iter(self.run_check(base, modified).values()))
            self.assertEqual(finding["severity"], "P0")
            self.assertEqual(finding["path"], "policy.json")
        self.assertTrue(self.run_check("[transfer]\ndouble=false", "[transfer]\ndouble=true", "policy.toml"))

    def test_proven_inline_and_ambiguous_locations(self):
        def position(old, new, patch, adds, deletes, rebuilt=False):
            result = self.run_check(
                old, new, "policy.toml", patch=patch, additions=adds, deletions=deletes, rebuilt=rebuilt
            )
            finding = next(iter(result.values()))
            return finding["side"], finding["line"]

        old = "[transfer]\ndouble=false"
        new = "[transfer]\ndouble=true"
        replacement = "@@ -2 +2 @@\n-double=false\n+double=true"
        self.assertEqual(position(old, new, replacement, 1, 1), ("RIGHT", 2))
        self.assertEqual(position(old, "[transfer]", "@@ -2 +1,0 @@\n-double=false", 0, 1), ("LEFT", 2))
        self.assertEqual(position(old, new, replacement, 1, 1, True), ("FILE", 0))
        self.assertEqual(position(old, new + "\n# comment", replacement + "\n+# comment", 2, 1), ("FILE", 0))
        moves = "@@ -2 +1,0 @@\n-double=false\n@@ -3,0 +3 @@\n+# comment"
        self.assertEqual(position(old + "\n", "[transfer]\n\n# comment", moves, 1, 1), ("FILE", 0))

    def test_ambiguous_data_fails_closed(self):
        for text in ('{"transfer":{},"transfer":{}}', "{bad json"):
            with self.assertRaises(Stop):
                self.run_check('{"transfer":{"double":false}}', text)

    def test_no_arbitrary_probe_in_config(self):
        from contracts import validate_contracts

        item = {"path": "config.json", "key": ["debug"], "equals": False, "severity": "P1"}
        validate_contracts([item])
        for data in (
            {"path": "../config.json"},
            {"severity": "P3"},
            {"command": "python"},
            {"key": []},
            {"path": "run.py"},
        ):
            with self.assertRaises(Stop):
                validate_contracts([item | data])


class BatchTests(unittest.TestCase):
    def test_every_file_and_previous_issue_once(self):
        from review_core import inspect_review
        from test_evidence import FILE, FINDING, result

        files = [dict(FILE, filename=f"{i}.py") for i in range(3)]
        changed = {f["filename"]: {("RIGHT", 1)} for f in files}
        calls = []

        def client(data):
            calls.append(data)
            return result(
                version=data["version"],
                chunk_id=data["chunk_id"],
                reviewed=list(data["files"]),
                rechecks=[
                    {
                        "id": i,
                        "evidence": "已复现正常输出",
                        "counterexample": "子进程继承 stdout",
                        "verdict": "refuted",
                    }
                    for i in data["verify"]
                ],
            )

        _, checks, manual = inspect_review(
            client, "v", files, changed, {}, {"old": dict(FINDING, path="1.py")}, batch_bytes=200
        )
        self.assertEqual([c["part"] for c in calls], [1, 2, 2, 3])
        self.assertEqual(len({c["version"] for c in calls}), 3)
        self.assertEqual(checks["old"]["verdict"], "refuted")
        self.assertEqual(manual, {})
        with self.assertRaises(Stop):
            inspect_review(client, "v", files, changed, {}, {}, batch_bytes=1)

    def test_last_part_omission_cannot_approve(self):
        from review_core import inspect_review
        from test_evidence import FILE, result

        files = [dict(FILE, filename=f"{i}.py") for i in range(2)]

        def client(data):
            return result(version=data["version"], reviewed=["file-0"])

        with self.assertRaisesRegex(Stop, "覆盖"):
            inspect_review(client, "v", files, {"0.py": set(), "1.py": set()}, {}, {}, batch_bytes=200)

    def test_explicit_second_engine_config(self):
        from reviewer import repositories

        content = (ROOT / "assets/reviewer.toml.example").read_text()
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "config"
            conf = content + '\n[repositories.verifier]\nengine = "claude"\nmodel = "example"\n'
            p.write_text(conf)
            p.chmod(0o600)
            with self.assertRaises(Stop):
                list(repositories(p))
            conf += (
                "\n".join(
                    line
                    for line in content.splitlines()
                    if line.startswith(("image =", "network =", "gateway_"))
                )
                + "\n"
            )
            p.write_text(conf)
            self.assertEqual(next(repositories(p))["verifier"]["engine"], "claude")
            p.write_text(conf + 'key = "forbidden"\n')
            with self.assertRaises(Stop):
                list(repositories(p))
