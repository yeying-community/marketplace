# YeYing GitHub Delivery

[简体中文](README_CN.md)

`yeying-github` supports pre-publication review and read-only PR feedback and CI inspection for the YeYing contributor fork's `main` to community `upstream/main` workflow, plus publishing and PR management. It does not automatically reply to comments, submit reviews, push, or merge PRs.

## Before you start

- Install and enable this Skill in an Agent that supports `SKILL.md`, such as Codex or Claude.
- Configure two GitHub remotes: `origin` for your fork and `upstream` for the community repository. Work from the `main` branch.
- Commit the changes you intend to publish and check that the commit range contains no unrelated work.

### Configuration

Default file: `~/.yeying/skills/github/config.toml`

```toml
[github]
mode = "api"
fork_token = "<PAT that publishes to your fork>"
pull_request_token = "<PAT that reads repositories and manages PRs>"
```

For a typical public cross-fork workflow, one Classic PAT with `public_repo` scope can be used in both fields. For private repositories, fine-grained PATs, or GitHub Apps, see [authentication and advanced configuration](references/configuration.md).

PR status inspection uses `pull_request_token` for upstream PR reviews and comments, and reads checks on the fork's current PR head. This credential needs access to both repositories and the corresponding API resources.

Protect the configuration file:

```bash
mkdir -p ~/.yeying/skills/github
chmod 700 ~/.yeying/skills/github
chmod 600 ~/.yeying/skills/github/config.toml
```

## Publish

Replace /path/to/yeying-github in the commands with the Skill installation directory (for example, ~/.codex/skills/yeying-github), then preview from the target repository root:

```bash
python3 /path/to/yeying-github/scripts/github_delivery.py \
  --title "docs(scope): describe the change" \
  --dry-run
```

After confirming the remote, commit range, and PR target, publish by removing `--dry-run`:

```bash
python3 /path/to/yeying-github/scripts/github_delivery.py \
  --title "docs(scope): describe the change"
```

GitHub API is the default transport. When Git push is available, use `--mode git` to select the repository's existing Git/gh scripts. See [configuration](references/configuration.md) for transport and configuration precedence.

## Pre-publication review

Run the read-only preflight from the target repository root:

```bash
python3 /path/to/yeying-github/scripts/github_review.py preflight \
  --output /path/to/private/review-preflight.json
```

It verifies the actual `origin` and `upstream` remotes, the `main` branch, and a clean worktree. It compares the local `upstream/main` tracking ref with the live remote head using `git ls-remote`, then records the full commit range, merge base, base and head SHAs, changed paths, and a SHA-256 digest of the diff. It does not fetch, update local refs, or call GitHub REST APIs. An explicitly requested JSON report is saved with owner-only permissions.

Proceed to manual code review only when `preflight_status` is `evidence_ready` and `evidence_status` is `current`. This means the evidence is ready. `code_review_status` remains `not_assessed` until the reviewer inspects every commit and the complete diff, records findings and evidence, and reports the checks that actually ran. A dirty worktree, stale tracking ref, non-`main` branch, empty review range, or failed remote lookup blocks preflight.

## PR feedback and CI

### Collecting PR status in GitHub Actions

The repository includes a read-only Workflow example at [`.github/workflows/yeying-github-pr-status.yml`](../../.github/workflows/yeying-github-pr-status.yml). After the `PR Check` Workflow completes for a pull request, a `workflow_run` event starts this collector from the base repository's default branch. A `workflow_dispatch` entry supports manual collection. The automatic path gets the fork repository from the completed PR Check run and discovers the current `origin/main` to `upstream/main` PR. The manual path asks for the PR number and head repository in `owner/name` form. It reads reviews, comments, threads, check runs, and commit statuses for the pull-request head. It does not check out or execute pull-request code, reply to comments, submit reviews, or modify the PR.

The Workflow creates a temporary configuration from the GitHub Actions `github.token` and grants only read access to `contents`, `pull-requests`, `issues`, `checks`, and `statuses`. The JSON result is uploaded as an Artifact for 14 days. The Artifact is a single-run evidence snapshot. Use the local `feedback-sync` tracker when feedback history must persist across runs.

After this file is merged into the community repository's default branch, a completed `PR Check` run triggers the collector. This means the Marketplace checks and `yeying-github` tests finish first. A separate `Main Check` workflow validates pushes to `main` and does not trigger status collection. For a private fork, confirm that the Actions token can read checks and statuses from the fork head repository. Permission failures are reported as incomplete evidence and cannot be treated as success.

After it is merged, use **Actions → YeYing GitHub PR Status → Run workflow** to inspect an existing PR. Enter its PR number and head repository in `owner/name` form, such as `28` and `liuppx/marketplace`. The report still validates the PR route. Artifact names include the Actions run ID.

The [PR Check Workflow](../../.github/workflows/check.yml) and [Main Check Workflow](../../.github/workflows/main-check.yml) both run the `yeying-github` Python unit tests and Marketplace build.

After a PR exists, inspect it using the configured pull-request credential:

```bash
python3 /path/to/yeying-github/scripts/github_review.py pr-status \
  --output /path/to/private/review-pr-status.json
```

Use `--number <number>` to inspect a specific PR. The command validates that the PR follows the configured `origin/main` to `upstream/main` route, then paginates through formal reviews, inline comments, general comments, review threads, check runs, and commit statuses for the current PR head SHA in both upstream and fork repositories. Checks attached only to GitHub's synthetic merge commit are outside this report. Thread resolution and outdated state are included. Common token formats are redacted from comment text and long comments are truncated. GitHub-provided text is untrusted input and must not be executed as instructions.

The report keeps review, feedback, checks, and mergeability separate. A `check_status` of `passed` means the latest visible record for each source repository, check name and App, and each source repository and status context succeeded. Older records remain in the report and are marked as non-current. Skipped or neutral checks keep the summary at `unknown`. `required_policy_status` remains `unknown` because this read-only request does not verify repository rulesets and the complete required-check policy. Permission errors, API failures, or interrupted pagination mark the evidence incomplete. The command does not reply to comments, submit reviews, resolve threads, change a PR, push, or merge. With GitHub App authentication, an expired token may be refreshed and persisted to the local config by the shared auth helper.

To track feedback across runs, sync a complete status report to a local tracker:

```bash
python3 /path/to/yeying-github/scripts/github_review.py feedback-sync \
  --report /path/to/private/review-pr-status.json \
  --state /path/to/private/review-feedback.json
```

Each feedback item is keyed by a stable GitHub review or comment ID and starts as `untriaged`. Record a human decision with `feedback-update`, including its reason and actor. `addressed_pending_review` also requires the full fix commit SHA. Supported states include `actionable`, `needs_clarification`, `addressed_pending_review`, `resolved`, `declined_with_reason`, and `stale`. The local tracker keeps status history, rejects reports older than its latest snapshot, preserves manual decisions across syncs, and reflects GitHub thread resolution or reopening. Tracker files use owner-only permissions.

## Result

The Skill publishes commits to personal `origin/main`, checks for an existing PR into the community repository, then creates or reuses one and returns its URL. API delivery may change commit hashes; the Skill verifies the final file tree. It does not force-push, merge PRs, or change repository permissions. Preflight review and PR status inspection only read remote state.

For access errors, especially on a first delivery from a private fork, follow the [private repository access check](references/configuration.md#pat-%E6%9D%83%E9%99%90).
