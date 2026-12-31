import json
import tempfile
import unittest
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import developer_quality


SCOPE = {"repository": "org/app", "document_paths": ["docs/design.md"], "review_required": False,
         "required_checks": ["upstream/github-actions/test"]}


class DeveloperQualityTests(unittest.TestCase):
    def test_offline_design_checks_identity_and_scope(self):
        design = {"repository": "org/app", "branch": "main", "number": 1, "url": "https://github.com/org/app/pull/1",
                  "state": "merged", "ci_status": "passed", "review_status": "unknown", "commit_sha": "a"*40,
                  "document_paths": SCOPE["document_paths"], "checks": SCOPE["required_checks"], "changed_files": 1,
                  "files": [{"filename": "docs/design.md", "status": "added"}]}
        value = {"design_scope": [SCOPE], "design_pull_requests": [design]}
        self.assertFalse(developer_quality.validate_design(value)["online_verified"])
        for change in ({"number": True}, {"branch": "dev"}, {"state": "open"}, {"ci_status": "pending"},
                       {"url": design["url"] + "?x"}, {"commit_sha": "a"*7}, {"review_status": "changes_requested"}):
            with self.subTest(change=change), self.assertRaises(developer_quality.QualityError):
                developer_quality.validate_design(dict(value, design_pull_requests=[dict(design, **change)]))
        for rows in ([], [SCOPE, dict(SCOPE, repository="org/other")], [SCOPE, SCOPE],
                     [dict(SCOPE, document_paths=["docs/../test.md"])], [dict(SCOPE, review_required=True)]):
            with self.subTest(rows=rows), self.assertRaises(developer_quality.QualityError):
                developer_quality.validate_design(dict(value, design_scope=rows))

    def write(self, directory, payload):
        path = Path(directory) / "evidence.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def test_solution_requires_option_comparison_and_full_criterion_coverage(self):
        payload = {
            "design_scope": [SCOPE], "summary": "Improve task delivery",
            "options": [
                {"name": "A", "tradeoffs": "small change"},
                {"name": "B", "tradeoffs": "larger migration"},
            ],
            "comparison": [
                {"option": "A", "reason": "compatible"},
                {"option": "B", "reason": "more invasive"},
            ],
            "recommendation": "A",
            "acceptance_criteria": [{"id": "AC-001", "description": "PR is traceable"}],
            "test_plan": [{
                "id": "TEST-001", "kind": "unit", "acceptance_criteria": ["AC-001"],
                "command": ["python3", "-m", "unittest"], "expected": "pass",
            }],
        }
        with tempfile.TemporaryDirectory() as directory:
            result = developer_quality.validate_solution(developer_quality.read_object(self.write(directory, payload)))
        self.assertEqual(result["acceptance_criteria"], ["AC-001"])

    def test_solution_rejects_uncovered_acceptance_criterion(self):
        payload = {
            "design_scope": [SCOPE], "summary": "x", "options": ["A", "B"],
            "comparison": [{"option": "A", "reason": "safer"}, {"option": "B", "reason": "faster"}],
            "recommendation": "A", "acceptance_criteria": ["must work"],
            "test_plan": [{"id": "T", "kind": "unit", "acceptance_criteria": ["AC-999"],
                           "command": "test", "expected": "pass"}],
        }
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(developer_quality.QualityError):
                developer_quality.validate_solution(developer_quality.read_object(self.write(directory, payload)))

    def test_solution_requires_each_option_in_comparison_once(self):
        payload = {
            "design_scope": [SCOPE], "summary": "x", "options": ["A", "B"],
            "comparison": [{"option": "A", "reason": "safer"}, {"option": "A", "reason": "repeated"}],
            "recommendation": "A", "acceptance_criteria": ["must work"],
            "test_plan": [{"id": "T", "kind": "unit", "acceptance_criteria": ["AC-001"],
                           "command": "test", "expected": "pass"}],
        }
        with self.assertRaises(developer_quality.QualityError):
            developer_quality.validate_solution(payload)

    def test_verification_rejects_passed_with_failed_result(self):
        payload = {
            "passed": True, "fresh_at": "2026-12-27T14:00:00Z", "environment": "isolated",
            "source_revisions": {"yeying-community/example": "a" * 40},
            "acceptance_criteria": ["AC-001"],
            "commands": [{"id": "T", "argv": ["./scripts/test.sh"]}],
            "results": [{"id": "T", "status": "failed", "exit_code": 1,
                          "acceptance_criteria": ["AC-001"]}],
        }
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(developer_quality.QualityError):
                developer_quality.validate_verification(developer_quality.read_object(self.write(directory, payload)))

    def test_verification_accepts_complete_passing_results(self):
        payload = {
            "passed": True, "fresh_at": "2026-12-27T14:00:00Z", "environment": "isolated",
            "source_revisions": {"yeying-community/example": "a" * 40},
            "acceptance_criteria": ["AC-001"],
            "commands": [{"id": "T", "argv": ["./scripts/test.sh"]}],
            "results": [{"id": "T", "status": "passed", "exit_code": 0,
                          "acceptance_criteria": ["AC-001"]}],
        }
        self.assertTrue(developer_quality.validate_verification(payload)["passed"])

    def test_pr_requires_full_sha_main_and_github_url(self):
        payload = {
            "repository": "yeying-community/marketplace", "branch": "main",
            "commit_sha": "a" * 40, "verification_commit_sha": "a" * 40,
            "url": "https://github.com/yeying-community/marketplace/pull/32",
            "number": 32, "state": "open", "ci_status": "pending", "review_status": "pending",
        }
        self.assertEqual(developer_quality.validate_pr(payload)["branch"], "main")

    def test_pr_rejects_short_sha_or_non_main_branch(self):
        payload = {"repository": "x/y", "branch": "feature", "commit_sha": "abc",
                   "verification_commit_sha": "abc",
                   "url": "https://github.com/x/y/pull/1", "state": "open",
                   "ci_status": "pending", "review_status": "pending"}
        with self.assertRaises(developer_quality.QualityError):
            developer_quality.validate_pr(payload)

    def test_pr_rejects_delivery_sha_that_was_not_verified(self):
        payload = {
            "repository": "yeying-community/example", "branch": "main",
            "commit_sha": "b" * 40, "verification_commit_sha": "a" * 40,
            "url": "https://github.com/yeying-community/example/pull/1", "number": 1,
            "state": "open", "ci_status": "pending", "review_status": "pending",
        }
        with self.assertRaises(developer_quality.QualityError):
            developer_quality.validate_pr(payload)

    def test_verification_rejects_missing_result_and_duplicate_result(self):
        base = {
            "passed": True, "fresh_at": "2026-12-27T14:00:00Z", "environment": "isolated",
            "source_revisions": {"yeying-community/example": "a" * 40},
            "acceptance_criteria": ["AC-001"],
            "commands": [{"id": "T1", "argv": ["test-one"]}, {"id": "T2", "argv": ["test-two"]}],
            "results": [
                {"id": "T1", "status": "passed", "exit_code": 0, "acceptance_criteria": ["AC-001"]},
                {"id": "T1", "status": "passed", "exit_code": 0, "acceptance_criteria": ["AC-001"]},
            ],
        }
        with self.assertRaises(developer_quality.QualityError):
            developer_quality.validate_verification(base)

    def test_verification_rejects_pass_without_test_criterion_mapping(self):
        payload = {
            "passed": True, "fresh_at": "2026-12-27T14:00:00Z", "environment": "isolated",
            "source_revisions": {"yeying-community/example": "a" * 40},
            "acceptance_criteria": ["AC-001", "AC-002"],
            "commands": [{"id": "T", "argv": ["./scripts/test.sh"]}],
            "results": [{"id": "T", "status": "passed", "exit_code": 0,
                          "acceptance_criteria": ["AC-001"]}],
        }
        with self.assertRaises(developer_quality.QualityError):
            developer_quality.validate_verification(payload)


if __name__ == "__main__":
    unittest.main()
