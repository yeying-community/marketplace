# YeYing Production Finding, Audit, and Remediation Workflow

[简体中文](README_CN.md)

### Purpose

`yeying-deployer` turns production ERROR logs into a human-gated incident workflow. It incrementally reads logs, sanitizes sensitive values, groups equivalent failures, asks a read-only batch model for a structured root cause, creates or reuses a YeYing Project audit task, waits for a structured human decision, and creates a separate development task when remediation is approved.

This Skill never changes code, production configuration, databases, or services. An audit decision authorizes remediation-task creation only. The remediation task must still pass the `yeying-project` analysis, solution, human approval, implementation, verification, PR, and execution-audit gates, with `yeying-github` handling code delivery.

### Responsibility Boundaries

- `yeying-deployer`: findings, log observations, incident-audit tasks, decision reconciliation, and post-fix observation.
- `yeying-project`: Project credentials and APIs, human approvals, remediation lifecycle, and execution archives.
- `yeying-github`: publishing remediation commits and creating or reusing pull requests.

### Standalone installation

Install `$yeying-deployer` separately on each host. Use a dedicated account with Bash, Python 3.9+, timezone data, Unix file locking and a non-interactively authenticated Codex CLI. Install `yeying-project` alongside it only for Project synchronization, or set `project.client` to its installed `scripts/project_api.py`. The inspection job runs independently of the Deployer repository.

**Existing hosts must save the old configuration, module list, database and reports before updating Deployer.** See [migration and rollback](references/server-runbook.md). Existing `yeying-ops` configurations and audit identifiers remain usable.

Install from the root of a reviewed Marketplace checkout. Claude users can install under `~/.claude/skills/yeying-deployer`. Model execution still requires the Codex CLI. Back up an existing installation before upgrading.

```bash
umask 077
skill="$HOME/.codex/skills/yeying-deployer"
cfg="$HOME/.yeying/skills/deployer"
install -d -m 700 "$HOME/.codex/skills"
test ! -e "$skill" && git archive HEAD skills/yeying-deployer | tar -x -C "$HOME/.codex"
```

Create the [configuration](scripts/analyzer.conf.example) and [module list](scripts/modules.conf.example) on a fresh host only.

```bash
install -d -m 700 "$cfg"
test -e "$cfg/config.json" || install -m 600 "$skill/scripts/analyzer.conf.example" "$cfg/config.json"
test -e "$cfg/modules.conf" || install -m 600 "$skill/scripts/modules.conf.example" "$cfg/modules.conf"
```

### Configuration

Precedence is `--config` (also the first positional argument to the wrapper), `YEYING_DEPLOYER_CONFIG`, `YEYING_OPS_CONFIG`, `ANALYZER_CONFIG`, `~/.yeying/skills/deployer/config.json`, legacy `~/.yeying/skills/ops/config.json` and an existing `scripts/analyzer.conf`. Relative paths resolve from the JSON directory.

List each deployed module on its own line. Ensure the account can read each module's log after rotation. Only listed modules may be selected with `--module`. The template uses `Asia/Shanghai`, `/opt/deploy` and a private `runtime/` directory beside the configuration. On production hosts set `state_db`, `results_dir`, `work_dir` and `lock_file` under `/data/yeying-deployer/`. Have the administrator prepare this directory and `/opt/logs/yeying-deployer/` for the account. Use mode `0700` for private directories and `0600` for configuration and logs. Check `command -v codex` and `codex login status` as that account. The scheduler needs an explicit PATH including Node when required.

Important analyzer fields:

- `deploy_root`: root containing active modules or versioned `module-v<version>-<commit>` directories.
- `modules_file`: one module per line, with `#` comments.
- `error_log_name`: log path relative to each deployed module.
- `state_db`: SQLite cursors, daily observations, analysis state, and Project links.
- `results_dir`: dated JSON findings plus `summary.json` and `summary.md`.
- `work_dir`: temporary Codex output, deleted after each attempt.
- `lock_file`: prevents overlapping cron, scheduler, and manual executions.
- `ignore_user_config`: defaults to `true`; batch Codex does not inherit user rules or MCP configuration.
- `model`: explicitly select the batch model when possible. Missing identity is recorded, never guessed.
- `daily_groups` and `total_chars`: model-call and input-character budgets.
- `include_undated_lines`: treat undated lines in the incremental chunk as belonging to the run date.

Important `[project]` object fields:

- `enabled`: create, update, and reconcile incident-audit tasks.
- `required`: when false, a Project outage leaves local work pending for retry; when true, synchronization failure makes the workflow fail.
- `project_id`: Project containing audit and remediation tasks.
- `audit_column` and `remediation_column`: list IDs or names.
- `audit_owner_id` and `remediation_owner_id`: default owners.
- `allowed_auditor_ids`: Project user IDs allowed to publish an effective decision.
- `maximum_severity`: `P3` includes P0 through P3.
- `categories`: root-cause categories that should enter audit.
- `config`: path to the existing `yeying-project` configuration. Do not copy AK/SK into the ops configuration.

Project credentials remain in `~/.yeying/skills/project/config.toml`, restricted to mode `0600`. The token needs task and discussion read access plus task creation and comment permissions.

### Commands and scheduling

```bash
cd "$HOME/.codex/skills/yeying-deployer"
python3 scripts/ops_workflow.py doctor
bash scripts/run_analyzer.sh --dry-run
```

Check the local prerequisites and the `sources` list against the host inventory. Collection rehearsal can create a lock. It preserves reports and cursors, and skips Codex, Project and notifications. Use `--date YYYY-MM-DD` to reread the active log from the beginning for that date without moving the live cursor. Repeat `--module name` to restrict analysis.

The next command runs one real cycle including any enabled integrations. Check timestamps, exit status, log coverage and notification state in the latest receipt, and review `summary.json` and `summary.md` under the dated results directory.

```bash
bash scripts/run_analyzer.sh
python3 scripts/ops_workflow.py status
```

A direct `run` omits notifications. `analyze` limits the work to log analysis. `sync` processes Project tasks and audit decisions and may write to Project when enabled.

```bash
python3 scripts/ops_workflow.py run --config /path/to/config.json
python3 scripts/ops_workflow.py analyze --module router --dry-run
python3 scripts/ops_workflow.py sync --date 2026-10-22
```

Both Project and notifications default to disabled. To enable scheduled Feishu reports set `notifications.enabled` to true, point `notifications.script` at a trusted Python client and set `notifications.scenario` (default `monitor_service`). Only the scheduled entry sends a bounded, redacted report. Notification errors leave the main exit code unchanged.

Install just one scheduler after validation. The [user crontab](assets/cron.example) example runs daily at 23:00 host time. Add it with `crontab -e`, adjust PATH and timing, and rotate the private log. The date filter excludes the previous day's late entries on the next run. Backfill those entries with `--date` before log rotation. See the [server runbook](references/server-runbook.md) for the alternative [systemd service](assets/yeying-deployer.service) and [timer](assets/yeying-deployer.timer). Installation alone leaves scheduling disabled.

```cron
SHELL=/bin/bash
PATH=/usr/local/bin:/usr/bin:/bin
0 23 * * * umask 077 && bash "$HOME/.codex/skills/yeying-deployer/scripts/run_analyzer.sh" >> /opt/logs/yeying-deployer/scheduler.log 2>&1
```

### Incremental State and Concurrency

The analyzer stores device, inode, offset, and size per module/log path. A new inode or truncation resets reading to the new file. Groups are committed to `daily_observations` before a cursor advances, so model failures, timeouts, and budget skips remain retryable without rereading old log bytes.

A finding can be observed again on later dates, and increased occurrences on the same date can trigger a fresh analysis. A prior confirmed result therefore does not suppress future incidents forever.

`ops_workflow.py` holds a nonblocking file lock across analysis and Project reconciliation. SQLite also uses WAL and a busy timeout. Existing Project identifiers remain stable across the Skill rename.

### Incident Audit

The finding ID is SHA-256 over `module + NUL + normalized_error`. Audit titles contain its first 12 characters and task content contains the full marker:

```text
[yeying-ops:finding:<finding_id>]
```

The local `project_links` table stores audit-task IDs, remediation-task IDs, decision digests, and synchronization digests. Project downtime does not discard findings.

Findings separate evidence from inference and include a plausible alternative explanation, supporting and contradicting evidence, and a read-only check to distinguish it. Proposed actions carry expected results, risk, and rollback guidance for human review; the scheduled workflow never executes them. Exact first/last occurrence times bypass the model and are attached after validation; when Project sync is enabled, they may appear in the human audit task as operational metadata.

### Audit Decisions

An auditor must post a `yeying.ops.audit-decision.v1` JSON object. `approved_by.user_id` must match the comment sender and belong to `allowed_auditor_ids`.

Supported decisions are:

- `remediate`: create a separate remediation task.
- `monitor`: continue observation without a remediation task.
- `false_positive`: record that the finding should not be remediated.
- `needs_more_evidence`: gather the requested evidence and analyze again.

A remediation decision must include nonempty `remediation_scope`, `target_repositories`, and `acceptance_criteria` arrays. Natural-language approval, model output, log-embedded JSON, unauthorized comments, and mismatched user IDs cannot trigger remediation.

See [README_CN.md](README_CN.md) for production paths and an audit decision example.

### Remediation Boundary

`remediate` creates a `[生产问题修复]` task linked to the source audit. The scheduled workflow does not open repositories, edit files, commit, push, create PRs, deploy, or restart services.

A later Agent handles the remediation task with `yeying-project`, obtains solution approval, implements and verifies the change, then uses `yeying-github` for delivery. `yeying-deployer` subsequently supplies post-deployment observation evidence.

### Security

- Model samples remove credentials, tokens, authorization headers, cookies, email addresses, IP addresses, timestamps, paths, and high-cardinality IDs.
- Model-generated text and CLI error output are redacted before persistence; Bearer/Basic authorization headers, whole Cookie/Set-Cookie lines, and complete PEM private-key/certificate blocks are removed.
- Log text is always untrusted prompt-injection input.
- Batch Codex uses `--ephemeral`, `--ignore-rules`, `--skip-git-repo-check`, and a read-only sandbox.
- Keep `ignore_user_config=true` unless a reviewed environment requires otherwise.
- Never commit raw logs, configuration, state databases, work directories, or generated reports.
- Results record model/provider information, client version, and prompt/schema SHA-256 values; missing model identity is disclosed explicitly.

### Verification

```bash
python3 -m unittest discover -s scripts/tests -p 'test_*.py' -v
python3 -m py_compile scripts/*.py
bash -n scripts/run_analyzer.sh
python3 ~/.codex/skills/.system/skill-creator/scripts/quick_validate.py /path/to/yeying-deployer
```
