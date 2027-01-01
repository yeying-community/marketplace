# Development workflow

This reference defines the operating contract for a YeYing Developer run. Project remains authoritative. Local JSON files make recovery and audit possible, but they cannot grant approval or complete a task by themselves.

## Task intake

Use an explicit task ID when the user provides one.

```bash
python3 ../yeying-project/scripts/project_api.py task --task-id 123
python3 ../yeying-project/scripts/project_api.py execution-review --task-id 123 --profile project
```

When no task ID is provided, inspect the workbench first.

```bash
python3 ../yeying-project/scripts/project_api.py projects
python3 ../yeying-project/scripts/project_api.py execution-inbox --project-id 8 --filter auto
python3 ../yeying-project/scripts/project_api.py tasks --project-id 8 --page 1 --pagesize 50
```

Select a task only when its repository, owner, scope, and next action are clear. An item in `ready` or `running` does not prove that its solution is approved. A task with a changed revision, pause, reassignment, or missing permission must be reread before any write.

The Project task response includes the current flow items. Use `project_api.py status --task-id <id> --flow-item-id <id>` only with an exact flow-item ID from that response and only when the corresponding work transition actually occurred. Record meaningful transitions such as approved implementation starting, a concrete blocker, or required evidence reaching acceptance. Never guess a flow-item ID, use `--completed` to stand in for PR creation, or infer Project status from the local lifecycle stage. Automation-managed tasks use their server execution protocol and current permissions.

## Binding and archive

Bind the product checkout before writing local evidence.

```bash
python3 ../yeying-project/scripts/project_lifecycle.py bind \
  --project-id 8 --task-id 123 --workdir "$PWD" \
  --source-tool codex --model "$YEYING_AGENT_MODEL"

python3 ../yeying-project/scripts/project_execution_archive.py start \
  --project-id 8 --task-id 123 --source-tool codex \
  --model "$YEYING_AGENT_MODEL" --session-id "$SESSION_ID" \
  --state .project/execution-123.json \
  --output-dir .project/execution-123 \
  --lifecycle-file .project/lifecycle-123.json
```

Pass a real model and session ID only when the host exposes them. If either value is unavailable, omit it and retain the missing reason in the archive. Append public events as they become available. Hidden prompts, hidden reasoning, platform traces, credentials, and raw sensitive output are never reconstructed.

Automation-managed tasks additionally use `execution-review`, `execution-request`, `execution-claim`, and `execution-report` with the Project execution protocol. A restricted Agent token cannot edit a task or publish a solution. Use the regular Project profile for permitted lifecycle writes, and keep the run secret in the private state file created by Project.

## Analysis and solution

Create local JSON records that match the lifecycle contract. The solution record should use stable criterion IDs so every acceptance requirement has a test owner.

```json
{
  "summary": "Short problem and recommendation",
  "background": "Explain the observed problem",
  "decision_points": ["Which tradeoff needs approval?"],
  "flow": ["Read the input", "Validate", "Show the result"],
  "change_scope": ["User-facing settings"],
  "risks": ["Compatibility with older clients"],
  "estimated_time": "2 hours",
  "estimated_cost": "USD 3",
  "design_scope": [{
    "repository": "yeying-community/example",
    "document_paths": ["docs/feature-design.md"],
    "index_paths": ["docs/README.md"],
    "required_checks": ["upstream/github-actions/check", "origin/github-actions/check"],
    "review_required": true
  }],
  "options": [
    {"name": "Option A", "tradeoffs": "..."},
    {"name": "Option B", "tradeoffs": "..."}
  ],
  "comparison": [
    {"option": "Option A", "reason": "..."},
    {"option": "Option B", "reason": "..."}
  ],
  "recommendation": "Option A because ...",
  "acceptance_criteria": [
    {"id": "AC-001", "description": "Observable behavior ..."}
  ],
  "test_plan": [
    {"id": "TEST-001", "kind": "unit", "acceptance_criteria": ["AC-001"], "location": "package/path", "expected": "..."}
  ],
  "documentation_impact": "...",
  "rollout": "...",
  "rollback": "..."
}
```

Validate and record the solution before requesting approval.

```bash
python3 scripts/developer_quality.py solution --file /tmp/solution.json
python3 ../yeying-project/scripts/project_lifecycle.py record \
  --state .project/lifecycle-123.json --kind solution \
  --file /tmp/solution.json --publish
```

Check `project_lifecycle.py proposal-status --state .project/lifecycle-123.json` before resuming. Wait while human approval is pending. If rejected, address the returned evidence, add `revision_note`, and resubmit. The [complete example](../../yeying-project/references/solution.json) illustrates the required public fields. The server preserves earlier versions.

## Independent design PRs

Use the [lifecycle contract](../../yeying-project/references/lifecycle.md) for the Project solution version, check identifiers, online checks and migration. After a human approves the published solution version in Project, use `approve` to read the decision. Publish only the declared design documents and optional indexes in a dedicated PR from each contributor main. Wait for merge before any feature edits or tests. Record each PR from its own checkout using the same absolute state path.

```bash
lifecycle="$HOME/.codex/skills/yeying-project/scripts/project_lifecycle.py"
state="$PWD/.project/lifecycle-123.json"
python3 "$lifecycle" approve --state "$state"
# After the independent documentation PR merges
python3 "$lifecycle" design-pr --state "$state" --number 42 --publish
python3 "$lifecycle" advance --state "$state" --to implementation
```

For multiple repositories add `--checkout /path/to/other` to each gated advance. Repeat the relevant advance before resuming work, starting verification (`--to verification`) and publishing the feature PR (`--to delivery`). A nonzero exit stops the operation. Record the blocker and resume only after checking the current evidence again.

## Implementation

Before editing, check the worktree and actual remotes.

```bash
git status --short --branch
git remote -v
git fetch origin main
```

Use the repository's current `main` workflow required by `yeying-github`. Keep unrelated changes untouched. Work in small, reviewable edits. For a defect, first add a focused regression that fails against the original behavior when that is practical. Then implement the smallest correction and retain the regression.

Record implementation decisions and meaningful scope changes with a lifecycle `implementation` record. If the task revision or approval changes, stop editing and reread Project.

## Tests and documentation

The repository's `scripts/test.sh` is the preferred product test entry when it exists. Use the suite levels that the task requires.

```bash
./scripts/test.sh --suite unit
./scripts/test.sh --suite integration
./scripts/test.sh --suite smoke
```

Use the configured `tester` checkout for E2E and user journeys. Read its product case guide and existing fixtures before adding a case. Give every new case a stable ID and an observable assertion. Do not add cross-product E2E cases to the product repository.

Before verification, record a documentation closeout. Include affected `docs` and `books/yeying` paths, whether each was updated, why no change was needed when applicable, and cross-project impact.

Create the final local commit on the repository's required `main` branch using only task-owned files, then run the required checks against that exact committed checkout. If a fix changes source after a check, create the next task-owned commit and rerun affected checks. This lets verification evidence name the exact tested commit while Project still records verification before external PR delivery.

## Verification evidence

Store one private verification JSON document with the commands and results. Every command needs one result with an exit code. A passed result has exit code zero. A required skipped, blocked, failed, or flaky result prevents `passed=true`.

```json
{
  "passed": true,
  "fresh_at": "2026-12-27T14:00:00Z",
  "environment": "local isolated service fixture",
  "source_revisions": {"yeying-community/example": "40-character-tested-commit-sha"},
  "acceptance_criteria": ["AC-001"],
  "commands": [
    {"id": "TEST-001", "argv": ["./scripts/test.sh", "--suite", "unit"]}
  ],
  "results": [
    {"id": "TEST-001", "status": "passed", "exit_code": 0, "acceptance_criteria": ["AC-001"], "summary": "..."}
  ],
  "failures": [],
  "skipped": []
}
```

Run the deterministic check and then record the lifecycle evidence.

```bash
python3 scripts/developer_quality.py verification --file /tmp/verification.json
python3 ../yeying-project/scripts/project_lifecycle.py record \
  --state .project/lifecycle-123.json --kind verification \
  --file /tmp/verification.json --publish
```

## Delivery and closeout

Run `yeying-github` preflight against the complete `upstream/main...HEAD` range. Review the full diff, security impact, compatibility, documentation, tests, and generated files before publication. Use its configured delivery wrapper for the commit and PR. Do not merge the PR.

Record the exact published SHA and URL plus observed PR state, CI state, and review state. The verified commit SHA must equal the delivered SHA for that repository. A delivery record for each affected repository is required.

The Project record for one repository can use this shape

```json
{
  "repository": "yeying-community/example",
  "branch": "main",
  "commit_sha": "40-character-published-commit-sha",
  "verification_commit_sha": "the-same-tested-commit-sha",
  "url": "https://github.com/yeying-community/example/pull/123",
  "number": 123,
  "state": "open",
  "ci_status": "pending",
  "review_status": "pending"
}
```

For a product plus Tester change, record each repository separately. Include the Tester SHA in the verification record for the E2E evidence. Do not mark an open PR, pending CI, or pending review as complete.

```bash
python3 scripts/developer_quality.py pr --file /tmp/pull-request.json
python3 ../yeying-project/scripts/project_lifecycle.py record \
  --state .project/lifecycle-123.json --kind pull_request \
  --file /tmp/pull-request.json --publish
```

Finalize and publish the execution archive, then link its manifest to the lifecycle.

```bash
python3 ../yeying-project/scripts/project_execution_archive.py finalize \
  --state .project/execution-123.json --result-file /tmp/result.md \
  --lifecycle-file .project/lifecycle-123.json
python3 ../yeying-project/scripts/project_execution_archive.py publish \
  --state .project/execution-123.json
python3 ../yeying-project/scripts/project_lifecycle.py archive-link \
  --state .project/lifecycle-123.json \
  --manifest .project/execution-123/manifest.json --publish
```

Only after PR, verification, archive, and required human acceptance are present should Project status be moved to its completion state. If the PR is awaiting review or CI, record that state and the next action instead.
