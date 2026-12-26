# Tester maintenance operations

This guide covers the single-invocation maintenance controller in this skill. The controller can be called by an external scheduler after deployment-specific validation. It exits after one bounded cycle and never installs, edits or enables cron, timers or another scheduler.

## Current capability

| Phase | Implemented behavior |
| --- | --- |
| Collect | Read overall quality, project case catalogs, configuration presence, newest attributable runs, execution attempts and sanitized failure exports |
| Select | Prefer shared environment blockers, deduplicate repeated evidence, honor cooldowns and rotate a coverage review even when tests pass |
| Analyze | Run Codex with a minimal temporary configuration, sanitized evidence and read-only independent clones of current community main |
| Repair | When `mode=repair`, edit configured repository copies inside Linux bubblewrap, with Git metadata read-only |
| Verify | Run operator-configured argv commands with bounded time and private logs, then require a fresh passing E2E execution artifact for the affected project |
| Deliver | When `delivery.enabled=true`, commit on the personal fork's main and invoke `yeying-github` in API dry-run and delivery modes |
| Report | The scheduled wrapper sends a bounded maintenance summary after each completed, deferred or failed invocation |
| Retain | Save source SHAs, evidence, model results, verification receipts, PR URLs and outcome state outside Git |

Repair and delivery need a project-specific verification environment. An analysis-only installation does not establish that automatic repair or PR delivery is operational. `doctor` lists projects without a configured E2E check. Missing model entitlement, expired Tester tokens, unavailable middleware and source conflicts remain visible blocked results.

## Installation and configuration

Install `yeying-tester` and `yeying-github` from the same reviewed Marketplace checkout into the Agent skill directory. Python 3.10 or newer, Git, Linux bubblewrap and a working Codex CLI are required for model execution. Collection and unit tests use the Python standard library. The GitHub skill handles its own TOML and authentication compatibility.

Repository preparation preserves each source checkout's GitHub remote transport. When a fetch fails, it tries the other canonical GitHub transport once, using SSH or HTTPS for the same owner and repository. SSH uses the invoking account's existing SSH configuration with noninteractive authentication and host-key verification. Existing source checkouts and their remotes stay unchanged. A transport timeout consumes the current cycle budget and stops that fetch. Failed Git commands retain bounded diagnostics in the invocation's private `git.log`.

Keep the existing read-only Tester connection in `~/.config/yeying/tester.json`. Copy [maintenance.json.example](../assets/maintenance.json.example) to `~/.config/yeying/tester/maintenance.json`, restrict it to mode `0600`, and update the repository paths and Codex locations. Restrict `state_dir` to mode `0700`.

```bash
install -d -m 700 ~/.config/yeying/tester ~/.local/state/yeying/tester-maintenance
install -m 600 assets/maintenance.json.example ~/.config/yeying/tester/maintenance.json
python3 scripts/maintenance.py --config ~/.config/yeying/tester/maintenance.json doctor
python3 scripts/maintenance.py --config ~/.config/yeying/tester/maintenance.json run --collect-only
python3 scripts/maintenance.py --config ~/.config/yeying/tester/maintenance.json verify-project warehouse
python3 scripts/maintenance.py --config ~/.config/yeying/tester/maintenance.json run --project router
python3 scripts/maintenance.py --config ~/.config/yeying/tester/maintenance.json status
```

These commands do not create a periodic task. A production deployment must record separately whether a scheduler has actually been configured and enabled.

### External daily scheduler

For a root-managed Linux deployment, a cron file can invoke one bounded maintenance cycle daily. Use the host's intended timezone explicitly, a separate nonblocking scheduler lock, and a private log under `state_dir`. This example matches the GPU test host layout. Adjust the installed skill path and configuration path on other hosts.

```cron
SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
CRON_TZ=Asia/Shanghai
0 3 * * * root flock -n /run/lock/yeying-tester-maintenance-cron.lock /root/.codex/skills/yeying-tester/scripts/maintenance-scheduled.sh /root/.config/yeying/tester/maintenance.json >> /data/test-results-private/maintenance/scheduler.log 2>&1
```

Install the cron file with owner `root:root` and mode `0644`. Create the log directory with mode `0700` and the log file with mode `0600`. The maintenance configuration remains mode `0600`. After installation, check `systemctl is-active cron`, inspect the cron file, run `doctor`, run one explicit scheduled-wrapper invocation, and inspect `status`, notification receipts and the private scheduler log. The outer `flock` prevents overlapping scheduled invocations. The controller has its own state lock as well. Tester batch activity is checked independently.

Setting `mode=repair` and `delivery.enabled=true` enables the controller to attempt a repair and PR delivery. Each affected project must also have a trusted E2E check that produces fresh passing evidence. `doctor` reports projects without E2E checks. The controller will refuse PR delivery when required verification is missing or fails. Do not label a unit test, stale report, or environment smoke check as E2E evidence. Model entitlement and Tester-token availability are also runtime prerequisites.

Scheduled reports reuse Deployer's `operator/feishu-notify/common.sh` and `feishu_reminder.py` through the configured scene. The wrapper maps the dedicated Tester webhook from its existing private env file into that scene for one child process. It does not copy webhook credentials into the maintenance JSON. The invocation receipt is created with private permissions under `TMPDIR` or `/tmp`, then removed after the report attempt. The Feishu message summarizes the selected projects, evidence-based classification, proposed action, verification and PR state, and any blocking reason. Raw model logs and credentials are not sent. A failed or deferred run is also reported from that invocation's private command receipt.

Use `scripts/maintenance-scheduled.sh` as the cron command. A direct invocation of `maintenance.py run` remains useful for manual work but does not send a Feishu message.

### Configuration ownership

| Key | Meaning and default |
| --- | --- |
| `schema_version` | Required value `1` |
| `mode` | `analyze` by default. `repair` permits edits only in isolated repository copies |
| `tester_config` | Private read-only Tester connection JSON. Explicit configuration overrides ambient `YEYING_TESTER_*` variables |
| `state_dir` | Private state, evidence, source copies and logs. Required |
| `private_report_root` | Optional host directory. Only the failed service name from the last 8 KiB of the matching batch test log is used. Raw log lines stay private |
| `local_source` | Trusted installed Tester, Node installation, community source root, local runtime and private environment file. Requires a shared batch lock |
| `published_report_root` | Optional local compatibility path to sanitized public report exports when an older Tester returns `404` for `/failures` |
| `source_repositories` | Product slug to existing source checkout. Dirty files, local branches and remotes are preserved |
| `projects` | Allowed products, their source repository list, explicit writable subset and trusted verification command definitions |
| `fork_owner` | Authorized contributor account. Required for repair mode, and distinct from the community owner |
| `test_lock_file` | Optional existing Tester lock file. Operator verification returns immediately on contention. Scheduled repair waits up to the configured limit |
| `agent.command` | Explicit Codex executable path |
| `agent.command_root` | Installation directory that must be visible read-only inside bubblewrap |
| `agent.auth_file` | Existing private Codex auth JSON. A temporary copy is removed after each subprocess. An optional top-level `url` supplies the model endpoint when `agent.provider_url` is unset |
| `agent.model` | Optional model already authorized for the deployment account |
| `agent.provider_url` | Optional HTTPS Responses API endpoint without embedded credentials. This explicit value takes precedence over `auth_file.url` |
| `agent.reasoning_effort` | Optional configured Codex reasoning effort |
| `delivery.enabled` | `false` by default. Requires explicit workflow authorization and usable verification before being enabled |
| `delivery.github_skill` | Installed `yeying-github` directory |
| `delivery.github_config` | Private GitHub skill configuration. Never exposed to the model process |
| `delivery.author_name`, `delivery.author_email` | Optional Git author identity for controller-created commits |
| `notifications.enabled` | `false` by default. Enables the scheduled Feishu report |
| `notifications.feishu_config` | Private env file containing the Tester webhook and optional signing secret |
| `notifications.deployer_common` | Deployer `operator/feishu-notify/common.sh` path |
| `notifications.scene` | Existing Deployer scene, `default_notify` by default |
| `notifications.prefix` | Text prefix for the maintenance report |

Relative configuration paths resolve against the maintenance JSON directory. `~` resolves to the invoking account. Unknown configuration fields are rejected. `tester.py --config <json> …` can select a different Tester connection for an interactive query.

The Codex credential JSON may contain `OPENAI_API_KEY` and an optional `url`, for example `{"OPENAI_API_KEY":"…","url":"https://relay.example/v1"}`. Keep the credential file at mode `0600`. The maintenance controller copies only the credential fields into the temporary Codex home and writes the endpoint into its temporary `config.toml`.

### Work and cost limits

| Limit | Default |
| --- | --- |
| `history_limit` | 10 attributable runs per product, maximum 50 |
| `failure_projects_per_run` | 1 failure investigation, maximum 5 |
| `agent_seconds` | 900 seconds per model phase |
| `cycle_seconds` | 3600 seconds per invocation, maximum 14400 |
| `verification_wait_seconds` | 600 seconds to wait for the shared test lock once a patch is ready, maximum 3600 |
| `retry_seconds` | 21600 seconds before reconsidering unchanged blocked or analyzed work |
| `coverage_interval_seconds` | 604800 seconds between completed coverage reviews of one product |
| `pr_recheck_seconds` | 86400 seconds before revisiting unchanged findings already delivered in a PR |
| `max_patch_files` | 25 changed files |
| `max_patch_bytes` | 256000 bytes across changed source files |

At most one additional product is chosen for a rotating coverage review. If it already has a failure investigation, the two activities share one model task. A complete source or API failure keeps the work retryable. A nonzero process result is never recorded as a repaired case.

Timeouts bound elapsed model time, and private logs are capped. This version does not enforce a monetary model-spend limit. Use a deployment-specific account and provider-side quota when a hard currency budget is required. State and workspaces currently need operator-managed retention. Do not place them on a small root filesystem without a retention policy.

## Verification and PR delivery

### Local source verification

Copy the `local_source` block in the example and set each project's `repositories` to Tester plus the exact dependencies in the installed `local-test-dependencies.json`. Set its `checks` to `[{"kind":"e2e","runner":"local-source","timeout_seconds":2700}]`. Point `test_lock_file` at the same lock used by full, incremental and manual runs. Run `doctor`, then `verify-project <project>`. The latter creates an isolated community checkout and writes private evidence under `state_dir/verify-<project>-*/`. It does not call Codex or publish. A passing receipt is required for each affected project when a repair runs.

To check a proposed Tester diff before publication, use `verify-project <project> --tester-patch <private-file>`. The file must have mode 0600 and apply cleanly to community main. Only the selected product directory and its matching case guide are allowed. Source inspection runs before and after execution. The receipt and source digests remain in the private verification directory. No commit or push is made by this command.

The installed service manager creates temporary local services, records Git revisions and stops the services on exit. Every dependency revision must match the reviewed community head. The candidate uses a separate browser runtime with read-only dependencies and isolated output. Book and Marketplace build and serve their candidate sites locally. The runner can check product-scoped Tester cases and documentation, Book, Marketplace and the wallet extension. Service implementation or shared harness edits require another isolated build and verification workflow. They remain blocked when only this runner is configured.

The optional boolean `local_source.trusted_node_checks` defaults to false. Enabling it runs ND-API-004 against the disposable Node database and sends actual DingTalk and Feishu notifications for ND-API-035 and ND-API-036. Use dedicated test bots. Only installed Tester code runs these three cases, after comparing the selected specs, helpers and Playwright configuration with the candidate. The sandbox receives neither Docker access nor bot credentials. Both result files have to pass and the combined scenarios must meet the previous baseline. Keep shared provider credentials and wallet signing keys outside the candidate sandbox. Missing fixtures, skips, failed assertions and unresolved causes remain visible in the report.

A shared preflight outage produces a single investigation attributed to the service owner when available. Case-level failures retain the previous execution date. Reports distinguish the most recent attempt from the last actual execution. Tracked pull requests are rechecked against the repository, fork, branch and recorded commit. A different head is reported separately. An unrelated pending fork commit blocks publication after verification, preserving the receipt for review.

### Custom checks

Verification checks are trusted operator configuration. A custom check contains `repository`, an optional `project`, an `argv` array, `kind` equal to `unit` or `e2e`, and an optional `timeout_seconds`. An E2E check also declares a relative `result_file` under the invocation's `output/` directory. The executable must arrange the real local product services and produce the same execution structure as Tester's `shared/reporters/analysis.ts`. Changes to shared Tester files or a dependency repository expand the required E2E set. Publication is refused until every affected product has a fresh check.

The sandbox exposes repositories under `/workspace/repositories/<slug>` and the current skill under `/skill`. It provides no deployment credentials, host home, Docker socket or running-service configuration. Commands therefore need an isolated test environment that is explicitly prepared for this workflow. A generic npm test command cannot create missing PostgreSQL, Redis, SMTP or wallet browser fixtures by itself.

The controller checks that E2E output is fresh, remains beneath the invocation's private output directory without symlink traversal, contains uniquely identified executed expected passes for the affected project, retains previously observed case IDs, source scenarios and counts, and contains no skipped, flaky or expected-failure cases. It also checks that verification did not modify the proposed source patch. This confirms the configured verification contract. It does not independently prove that arbitrary operator-supplied commands used real services. Review those commands against the E2E authenticity standard.

Repository editing cannot change Git metadata, deploy files, scheduler definitions, credentials or runtime configuration. Publication additionally rejects newly added skips, exclusive tests, expected failures, mock fulfillments, fixed sleeps, test-file deletion, binary files, symlinks and credential-shaped additions. These checks catch common mistakes. They do not prove that an assertion has not been semantically weakened. Maintainer review remains required.

The delivery controller preserves the contributor-main workflow. It inspects pending fork history for repositories that the selected project is allowed to change. Unrelated unmerged work blocks publication only when the proposed patch touches that same repository, so an open Tester pull request does not stop independent product maintenance. It creates no feature branch, never force-pushes, never merges and never changes branch protection. API delivery may recreate commit SHAs, so the receipt records the verified remote commit. Partial delivery across repositories remains visible in private delivery logs and must be reconciled before another attempt.

## Evidence, concurrency and recovery

```text
state_dir/
  maintenance.lock
  state.json
  latest.json
  runs/<UTC-run-id>/
    evidence.json
    work-items.json
    summary.json
    <project>-<kind>/
      source-commits.json
      git.log
      analysis.json
      repair.json
      verification.json
      analysis.log
      repair.log
      delivery-<repository>.log
      workspace/
```

Files are mode `0600`, directories are mode `0700`. Raw model event logs stay in private state because model output and tool output can contain sensitive source context. Only sanitized evidence and reviewed PR text may leave this directory. Temporary model auth copies are deleted after the invocation. A process timeout or stop signal kills its process group.

The maintenance lock prevents overlapping invocations. An active or queued Tester batch defers model work. A repair prepared during another batch waits on Tester's existing batch lock for at most `verification_wait_seconds`, reserving at least two minutes of the cycle for execution. Manual verification and the maintenance lock remain nonblocking. Analysis may still overlap a batch that starts after the initial snapshot, so the model process has no access to test services or deployment files. Shared production network access remains a limitation because the model endpoint and GitHub need outbound connectivity. Bubblewrap is a filesystem and process boundary, with the host network deliberately shared.

To stop a running invocation, send `SIGTERM` to its controller process and inspect `latest.json` and the private logs. No background daemon is installed by this skill. To suspend an externally managed periodic invocation, disable that scheduler entry independently. Preserve state when diagnosing repeated blockers. Deleting state discards cooldown history and can cause repeated analysis or PR work.

## Behavior verification

```bash
python3 -m unittest discover -s tests -v
python3 /path/to/skill-creator/scripts/quick_validate.py .
```

These tests validate the maintenance implementation, including controlled process fixtures. They are separate from the community products' real-service E2E evidence. Method references and licensing notes are maintained in [upstream methods](upstream-methods.md).
