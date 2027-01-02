# YeYing Project Collaboration

[简体中文](README_CN.md)

`yeying-project` helps Codex, Claude, and other Agent Skill-compatible tools manage Project work, including analysis, solution approval, verification, PR delivery, and execution archives.

### Install and use

Install `skills/yeying-project/` in your Agent's skill directory, then reload the Agent. Common locations:

- Codex: `~/.codex/skills/yeying-project/`
- Claude Code: `~/.claude/skills/yeying-project/`

Ask the Agent for the task you need, for example:

- “Use yeying-project for Project task 178. Read the task and discussion, prepare a solution and acceptance criteria, and wait for approval before implementation.”
- “Sync the reviewed community documents to the Project file cabinet and verify them by reading them back.”

### Configuration

Default file: `~/.yeying/skills/project/config.toml`

```toml
[project]
url = "https://project.example.com"
access_key = "yyak_..."
secret_key = "<shown once when created>"

[agent]
access_key = "yyak_..." # optional restricted Agent execution token
secret_key = "<shown once when created>"

[tester]
path = "../tester" # optional; relative to the active product project root
```

Configuration priority: command-line `--config` → `YEYING_PROJECT_CONFIG` → the default file. `YEYING_PROJECT_URL`, `YEYING_PROJECT_AK`, and `YEYING_PROJECT_SK` override their corresponding TOML fields. Requires Python 3.9 or later; Python 3.9 and 3.10 also require `tomli`.

Create a regular token in Project under **Settings → Access Tokens** and select a project you belong to. For local Agent claim, report and bounded observation calls, create a separate token with **Agent Execution** and place it under `[agent]`. This token cannot edit tasks, create runs, change workflow state, post comments, or access the file cabinet. Grant File Cabinet access to the regular token only when the workflow needs it. Save both keys in the config file; the Secret Key cannot be viewed again after the creation dialog closes. Protect the file:

```bash
mkdir -p ~/.yeying/skills/project
chmod 700 ~/.yeying/skills/project
chmod 600 ~/.yeying/skills/project/config.toml
```

Run this read-only connection check from the skill directory:

```bash
python3 scripts/project_api.py projects
```

### Boundaries

- Upgrade the Project API and web client before publishing a [structured solution](references/solution.json). Use `proposal-status` to check the decision. For a rejected version, `proposal-revision --state FILE --output NEW_FILE` restores the proposal and its original requests. Fill in `revision_note` and any requested itemized responses with supporting references. Publish against the returned `base_revision` and wait for human review. Use `approve` to verify the decision against the stored version. See the [lifecycle](references/lifecycle.md).
- Implementation starts only after solution approval is recorded in Project. Mark a task complete only after verification, PR details, and the execution archive are recorded.
- Never put AK/SK in a repository, task comment, or execution archive. Do not claim to have captured hidden prompts or reasoning unavailable from the Agent host.
- Put cross-product E2E cases in the shared `tester` repository. Configure `[tester].path` only when needed.

### Details

- [Skill instructions](SKILL.md)
- [Task lifecycle](references/lifecycle.md)
- [Execution archive and recovery](references/execution-archive.md)
- [File cabinet document sync](references/document-sync.md)
- [API and authentication](references/api.md)
- [Local Agent execution API](references/execution-api.md)

## Review and follow-up

For a daily overview run `execution-daily --project-id 8`. One signed read with regular project credentials returns your pending reviews, assigned follow-ups and blocked tasks you own. Each group shows its total and up to five tasks. Groups can overlap. Overdue reviews come first, followed by priority for pending proposals or blocked tasks, then risk and waiting time. An older server that returns a regular page will trigger an upgrade message. The command never sends reminders or approves a gate.

Run `execution-inbox --project-id 8 --filter auto` with regular project credentials to see your task queue. Before acting, use `execution-review --task-id 123` for a fresh read of the current target, evidence, gates, execution report, next step and budget. It defaults to the restricted agent credentials. Use `--profile project` to explicitly select regular credentials.

Use `execution-inbox --project-id 8 --filter solution_mine` for proposals waiting on you or `solution_others` for those waiting on someone else. The server lists the longest waits first. `solution_counts` covers both queues across all pages. The optional `solution_review` object shows the action, owners, elapsed seconds and a short preview. Use `proposal-status --include-document` to read the complete proposal and return reason before revising it. The original filters still work with older servers.

`execution-waits --project-id 8` uses one regular signed request to find the longest known wait in each queue. It reports counts, median and maximum durations separately for review and revision. The sample covers up to 200 recent proposal events from unfinished tasks visible in your workbench. Check unknown start times, truncation and unpaired decisions before drawing conclusions. A missing duration is distinct from zero seconds.

`execution-history --task-id 123` uses the regular project profile to read up to 100 gate events with server-paired review and revision intervals. It omits proposal documents and written evidence, leaving incomplete intervals unknown. Use `execution-review` for the current decision and evidence.

With the appropriate project or task role, `execution-follow-up` can set one assignment using both the task revision and follow-up version. Include the owner, reason, next action, a time with an explicit offset, and the condition for resuming. Re-read on conflict or uncertain delivery. Approvals, changes to human-authored assignments and resolution require a signed-in person. See the [execution contract](references/execution-api.md) for examples.

Use `--returned-proposal-id` and `--gate-revision` together to link a new assignment to a rejected proposal. After resubmission, `proposal_changed` prompts the owner to check the original assignment.

After linking a PR, re-read the review for the new revision, GitHub queue state, required Tester suite and evidence counts. When `review.permissions.sync_github` is true for the regular profile, `execution-sync --task-id 123 --revision 6` queues a check for the reviewed revision. Re-read on conflicts.

## Execution budgets and local stopping

Task-wide authorization time, run count, Tokens and micro-USD limits are optional and cumulative across revisions, pauses and retries. Unknown usage stays unknown, client-reported costs remain unverified by provider billing, and increasing or removing an existing limit requires a logged-in human.

Use `execution-plan` with a JSON proposal, claim budgeted runs with `--supervised`, and declare only the `--usage-metric` values the host can supply. Token or cost budgets require a private, run-bound cumulative usage file. The local supervisor stops its own process session at the monotonic deadline, on invalid or exhausted usage, or when Project control is unavailable. It saves and uploads separate stop observations, with durable retries through `execution-observe --retry`.

An observation credential allows bounded reporting after ordinary authorization is revoked. It cannot resume execution or approve a task. Generic supervision reports native host interruption as unavailable. Full-page budget interaction, native model interruption and provider billing still require their own verification. See the [execution contract](references/execution-api.md) for file formats, final settlement and rollout order.
