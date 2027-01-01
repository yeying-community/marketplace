# YeYing Developer

[简体中文](README_CN.md)

`yeying-developer` drives a YeYing Project development task through design, implementation, tests, Project updates, and a reviewed GitHub pull request. It coordinates existing skills instead of creating a second task system.

- `yeying-project` owns task facts, approvals, lifecycle records, execution archives, and task state.
- The product repository owns code, design documents, and product-local tests.
- `yeying-tester` owns shared user journeys and end-to-end tests.
- `yeying-github` owns commits, fork publication, pull request creation or reuse, and PR evidence.

The Skill never edits code without a traceable Project solution approval. It never merges a PR, deploys services, force-pushes, or changes branch protection.

## Scope

Use it when a task needs a complete path from Project intake to a reviewable PR

- Read an explicit Project task or show eligible workbench items
- Analyze requirements, scope, constraints, risks, and dependencies
- Compare solutions and obtain a traceable owner approval
- Implement product behavior and regression coverage
- Maintain shared Tester cases for cross-product user journeys
- Run fresh unit, integration, smoke, and E2E checks when applicable
- Update Project lifecycle records, test evidence, PR metadata, and execution archives
- Publish the task-owned commit and PR through `yeying-github`

Use `yeying-github`, `yeying-deployer`, or `yeying-tester` directly for a standalone code review, production inspection, or Tester quality maintenance run.

## Engineering principles

- Build evidence in order through requirements, solution, approval, implementation, documentation closeout, verification, delivery, and audit.
- Give every acceptance criterion a stable ID and a matching test-plan entry.
- Preserve failed, skipped, blocked, and flaky results. They are not passing evidence.
- Prefer a regression that reproduces a defect before applying the smallest correction.
- Debug by comparing known-good and failing evidence, stating hypotheses and alternatives, and running a distinguishing check.
- Use real observable user outcomes for E2E. A unit test or static API check cannot be labeled E2E.
- Review the complete `upstream/main...HEAD` diff for compatibility, security, dependencies, generated files, tests, and documentation.
- Link Project, source changes, Tester evidence, PRs, and archives with task IDs, commit SHAs, and PR URLs.

Read [the development workflow](references/development-workflow.md) for the operating sequence and [the quality gates](references/quality-gates.md) for the evidence contract and open-source methods reviewed.

## Quick workflow

The examples assume a product checkout is selected and the three companion skills are installed.

### Task intake

```bash
python3 ../yeying-project/scripts/project_api.py task --task-id 123
python3 ../yeying-project/scripts/project_api.py execution-review --task-id 123 --profile project
```

Without a task ID, inspect the workbench and task list. Select one explicitly when multiple tasks are eligible.

```bash
python3 ../yeying-project/scripts/project_api.py projects
python3 ../yeying-project/scripts/project_api.py execution-inbox --project-id 8 --filter auto
python3 ../yeying-project/scripts/project_api.py tasks --project-id 8 --page 1 --pagesize 50
```

After an actual work transition, update Project with an exact `flow-item-id` returned by a fresh `task` response. Never guess an ID or treat a local lifecycle stage as Project status. Automation-managed tasks use their execution protocol.

### Binding and archive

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

Omit model or session arguments when the host does not expose them. The archive records the missing reason. It never invents hidden prompts, hidden reasoning, internal platform traces, or credentials.

### Analysis, solution, and approval

Record `analysis` and then `solution`. The solution must compare feasible options, state a recommendation, define stable acceptance criteria, map every criterion to a test, and describe documentation, compatibility, security, operations, and rollback impact.

Validate the solution locally before recording it.

```bash
python3 skills/yeying-developer/scripts/developer_quality.py solution --file /tmp/solution.json
python3 ../yeying-project/scripts/project_lifecycle.py record \
  --state .project/lifecycle-123.json --kind solution \
  --file /tmp/solution.json --publish
```

List all affected repositories in [design_scope](references/development-workflow.md). Project links the human decision to the reviewed version. Use `proposal-status` to check feedback and add `revision_note` on resubmission. A revised solution requires a new review. The approve command only reads a human decision.

### Independent design PRs

Publish a separate PR per repository for the agreed design documents and indexes under `docs/`. Once merged, run `design-pr` from each checkout using the same absolute state path. Wait for all repositories before implementation or tests.

```bash
lifecycle="$HOME/.codex/skills/yeying-project/scripts/project_lifecycle.py"
state="$PWD/.project/lifecycle-123.json"
python3 "$lifecycle" approve --state "$state"
# After the design PR has merged
python3 "$lifecycle" design-pr --state "$state" --number 42 --publish
python3 "$lifecycle" advance --state "$state" --to implementation
```

Add `--checkout` for each additional repository. Repeat the [online lifecycle check](../yeying-project/references/lifecycle.md) on resume, rollback, before testing and before delivery. The offline `developer_quality.py design` check covers format and repository coverage.

### Implementation and testing

Read repository contribution rules, test entrypoints, and existing implementation. Keep the YeYing contributor `main` workflow and preserve unrelated worktree changes.

Product-internal tests stay in the product repository. Cross-product user journeys and E2E cases go in the shared `tester` checkout selected by Project configuration. Use stable case IDs, isolated data, explicit cleanup, and observable assertions.

Inspect `docs` and `books/yeying` before verification. Update them when behavior, APIs, configuration, permissions, deployment, or maintenance contracts change. Record a documentation closeout even when no update is needed.

### Verification

Create the final local commit on the required `main` branch, then run all required checks against that exact committed checkout. Save the full source SHA for each affected repository along with each command, environment, time, exit code, report location, and acceptance-criterion link. If source changes after a check, create a new commit and rerun affected checks.

```bash
python3 skills/yeying-developer/scripts/developer_quality.py verification --file /tmp/verification.json
python3 ../yeying-project/scripts/project_lifecycle.py record \
  --state .project/lifecycle-123.json --kind verification \
  --file /tmp/verification.json --publish
```

Use `passed=true` only when every required command ran and passed. A failed, skipped, blocked, flaky, cleanup-failed, or stale result cannot be treated as passing evidence.

### PR and Project closeout

Run `yeying-github` read-only preflight, inspect the complete diff, run the applicable checks, and publish the task-owned commit and PR through its delivery wrapper. Do not bypass the fork and upstream routing.

Record each affected repository with its repository name, `main` branch, full commit SHA, PR URL, number, CI state, and review state. Finalize the execution archive and link it to Project.

```bash
python3 skills/yeying-developer/scripts/developer_quality.py pr --file /tmp/pull-request.json
python3 ../yeying-project/scripts/project_lifecycle.py record \
  --state .project/lifecycle-123.json --kind pull_request \
  --file /tmp/pull-request.json --publish

python3 ../yeying-project/scripts/project_execution_archive.py finalize \
  --state .project/execution-123.json --result-file /tmp/result.md \
  --lifecycle-file .project/lifecycle-123.json
python3 ../yeying-project/scripts/project_execution_archive.py publish \
  --state .project/execution-123.json
python3 ../yeying-project/scripts/project_lifecycle.py archive-link \
  --state .project/lifecycle-123.json \
  --manifest .project/execution-123/manifest.json --publish
```

A PR waiting for review or CI remains in the appropriate Project state with an owner, blocker, recovery condition, and next check time. Complete the task only after required evidence and human acceptance are present.

### Configuration

This Skill has no independent credentials or task configuration. It reuses three existing sources

| Configuration | Purpose | Default location |
| --- | --- | --- |
| Project TOML | Project API, task discussions, lifecycle, and execution APIs | `~/.yeying/skills/project/config.toml` |
| GitHub TOML | `yeying-github` fork and PR authentication | `~/.yeying/skills/github/config.toml` |
| Project `[tester]` | Shared Tester checkout path | Sibling `tester` checkout next to the product |

Project resolves `--config`, `YEYING_PROJECT_CONFIG`, then its default path. GitHub resolves its configured `--config`, `YEYING_GITHUB_CONFIG`, and default path. Tester uses `[tester].path` from the Project TOML, with relative paths resolved from the product root. Without that field, it uses the sibling `tester` directory.

Keep all three configurations outside Git with owner-only permissions. Never put AK, SK, PAT, cookies, test passwords, or private keys in lifecycle files, reports, PR bodies, or archives. Project state and archives live under the Git-ignored product `.project/` directory.

Runtime dependencies are Python 3.9 or newer, Git, the product's existing test tools, and the shared Tester environment when E2E is required. The host supplies model and client identity through `YEYING_AGENT_*` variables or command arguments. The Skill never guesses them.

The local quality helper checks evidence shape, criterion coverage, exit-code consistency, and the match between delivered and verified SHA. It does not run tests or prove that the supplied commit, timestamp, command, or report is genuine. The implementer must run each command and inspect the real report and checkout. It never contacts Project or GitHub and never changes Git.

## Blocking and recovery

- Stop editing when Project revision, scope, approval, or permissions change. Reread the task.
- Preserve unrelated worktree changes and report their exact paths.
- Keep failed evidence and classify the problem as product, test, dependency, or environment.
- Do not mark a PR or CI blocker complete. Record its recovery condition and next check.
- Retry with the same task, lifecycle files, and execution ID to avoid duplicate tasks, comments, attachments, or PRs.

## Skill validation

```bash
python3 -m unittest discover -s skills/yeying-developer/tests -v
python3 /path/to/skill-creator/scripts/quick_validate.py skills/yeying-developer
npm run check
```
