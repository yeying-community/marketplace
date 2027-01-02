# YeYing Router model catalog maintenance

[中文说明](README_CN.md)

Use `$yeying-router` in a Router checkout to verify official model IDs, prices, capabilities, endpoints and lifecycle changes. The [catalog contract](references/router-catalog-contract.md) describes the evidence and migration checks. A server can invoke the installed Skill directly. Each command runs once and exits. Installing the Skill leaves scheduling to the host operator.

## Server installation

Use a dedicated unprivileged account with Bash, Python 3.10+, Git, Go matching Router's `go.mod`, a non-interactive Codex CLI, and tools to search and read provider websites. From a reviewed Marketplace checkout, install both Skills and the [configuration template](assets/catalog.json.example). For upgrades, check installed versions first and preserve private settings.

```bash
umask 077
install -d -m 700 ~/.codex/skills ~/.config/yeying/router ~/.local/state/yeying/router-catalog
chmod 700 ~/.codex
cp -R skills/yeying-router skills/yeying-github ~/.codex/skills/
cd ~/.codex/skills/yeying-router
test -e ~/.config/yeying/router/catalog.json || install -m 600 assets/catalog.json.example ~/.config/yeying/router/catalog.json
```

Live delivery runs generated Go tests in Linux bubblewrap. On Debian or Ubuntu, the administrator can install `bubblewrap`, `build-essential` for SQLite and `cron`. Install Go under `/usr/local/go` or `/usr`. Check namespace support as the service account. Read-only rehearsal can run without bubblewrap.

```bash
bwrap --unshare-all --ro-bind /usr /usr --ro-bind /lib /lib --ro-bind-try /lib64 /lib64 -- /usr/bin/true
go version
```

Prepare a dedicated Router clone, replacing `YOUR_FORK` with the contributor's GitHub account. Configure the service account's global Git author name and email. Keep deployments and developer worktrees separate.

```bash
mkdir -p ~/code
git clone --branch main https://github.com/YOUR_FORK/router.git ~/code/router-catalog
git -C ~/code/router-catalog remote add upstream https://github.com/yeying-community/router.git
git -C ~/code/router-catalog fetch upstream main
git -C ~/code/router-catalog var GIT_AUTHOR_IDENT
(cd ~/code/router-catalog && go mod download)
```

### Configuration

Edit `~/.config/yeying/router/catalog.json` (mode `0600`). Each invocation reads this file unless `--config <file>` selects another. Paths must be absolute or start with `~/`, which resolves under the invoking account.

| Field | Meaning and default |
| --- | --- |
| `schema_version` | Required value `1` |
| `router_repo` | Dedicated clean `main` checkout with contributor `origin` and community `upstream` |
| `provider_scope` | Optional, non-empty unique list of canonical provider IDs that exist in the current Router catalog. Omit it to keep full-catalog behavior. See [provider scope](references/provider-scope-and-dual-host.md) |
| `provider_rotation` | Defaults to `all` for the configured scope. Use `weekly` for one group per Shanghai calendar day |
| `state_dir`, `lock_file` | Private receipts and nonblocking lock outside the checkout. Use directories with mode `0700` |
| `codex_command`, `codex_home` | Check the executable with `command -v codex`. Private `CODEX_HOME` with mode `0700` contains both Skills, authentication and MCP settings |
| `search_mcp_server` | Replace the placeholder with an enabled MCP search server. Search the provider domains and provide a tool for reading original pages |
| `github_config` | Private `yeying-github` TOML, mode `0600`. The example uses `~/.yeying/skills/github/config.toml` |
| `timeout_seconds` | Codex time limit, default 3600 seconds, range 60–14400. The example sets 7200 |
| `max_log_bytes`, `retention_runs` | Codex per-stream stop threshold, default 16 MiB, range 1–100 MiB. Keep 60 runs by default, range 2–365 |
| `model`, `reasoning_effort` | Optional Codex overrides. Effort accepts `low`, `medium`, `high` or `xhigh` |

Authenticate as the service account and check `codex login status`. Use the same `CODEX_HOME` for installation, authentication, MCP configuration and execution. Configure a [search gateway](references/server-runbook.md#search-gateway) and page retrieval. Router's inference endpoint alone cannot perform this search. For Brave Search, obtain a key from the [Brave dashboard](https://api-dashboard.search.brave.com/login).

Follow the installed [yeying-github configuration guide](../yeying-github/references/configuration.md) for fork writes, PR management and checks on both repositories. Provide non-interactive Git fetch access to both remotes. Keep credentials in private files and production database credentials off the account.

### Rehearsal and delivery

```bash
cd ~/.codex/skills/yeying-router
python3 scripts/catalog_cycle.py doctor
python3 scripts/catalog_cycle.py plan
bash scripts/catalog-scheduled.sh --dry-run
python3 scripts/catalog_cycle.py status
```

Preflight checks configuration, files, Git routing and MCP registration, and counts local providers. Check that `missing_verification_commands` is empty before live runs. Rehearsal uses a disposable clone of local `main`, invokes the model and records private receipts without publishing. Live runs refresh the remotes in the disposable clone. The source checkout stays intact. Inspect `state_dir/runs/<run_id>/receipt.json` for provider coverage, queries, official URLs and timestamps. Incomplete coverage blocks delivery. A missing list entry cannot establish retirement. Unknown prices stay unresolved.

**The following invocation can commit and create or update a PR.** Verify the account and scope, run once and inspect the test receipts, full diff and PR head before scheduling.

```bash
bash scripts/catalog-scheduled.sh ~/.config/yeying/router/catalog.json
python3 scripts/catalog_cycle.py status
```

The wrapper runs `python3 scripts/catalog_cycle.py --config ~/.config/yeying/router/catalog.json run`. Verified changes produce an incremental snapshot, unique idempotent migration, tests and a verification record. Delivery through `yeying-github` follows `go test ./internal/admin/model` and PR preflight. No change produces no empty PR. The workflow never merges, migrates production or edits manual channel switches, prices, endpoints or group routes.

### Provider scopes and two hosts

See [provider scope and dual-host operation](references/provider-scope-and-dual-host.md) for the `provider_scope` allowlist, the domestic and non-domestic assignments, shared-fork scheduling, and recovery checks. `doctor`, `plan`, receipts and `status` expose the active scope and digest. When `provider_scope` is configured, `all` and `weekly` apply only to those provider IDs. Keep the two hosts' private configs, weekly state, receipts and locks separate. Use a fresh `state_dir` when first enabling scope on a host with existing weekly state.

### Weekly coverage

Set `"provider_rotation": "weekly"` in the private config. The `plan` command previews all seven groups and today's `selected` IDs without invoking Codex. Each provider appears once. Daily provider counts differ by at most one. The allocator distributes larger model catalogs first. For 22 providers, one day has four providers and the other six have three each.

Selection uses the start date in Asia/Shanghai, including for runs that cross midnight. The first live run in a Monday-to-Sunday week records the refreshed inventory and active scope in `state_dir/provider-week.json`. Retries use the same group. With no scope configured, new providers appear in `deferred` until next week. For scoped hosts, assign each new provider to one host explicitly. Preview and rehearsal use local main and never create a weekly assignment. Missing assigned providers or evidence stop delivery. A daily `no_change` applies only to that group. Check the week's live receipts to establish actual coverage. Skipped or failed days do not count as completed.

### Daily scheduling

Use the account's **user crontab** via `crontab -e`. Adjust the example 23:00 Shanghai time and tool paths. If cron lacks `CRON_TZ` support, convert to host time. Include Go, Node, Codex and MCP executables in the non-interactive path.

```cron
SHELL=/bin/bash
PATH=/usr/local/go/bin:/usr/local/bin:/usr/bin:/bin
CRON_TZ=Asia/Shanghai
0 23 * * * umask 077 && bash "$HOME/.codex/skills/yeying-router/scripts/catalog-scheduled.sh" >> "$HOME/.local/state/yeying/router-catalog/scheduler.log" 2>&1
```

Use one entry per controller configuration. The local controller lock skips overlapping scheduled and manual runs on the same host. Two hosts sharing a fork need disjoint provider scopes, staggered schedules and stale-head handling as described in [provider scope](references/provider-scope-and-dual-host.md). Inspect `crontab -l`, then check `scheduler.log`, `status` and the receipt after the first scheduled run. Rotate the scheduler log separately. Remove only that entry to stop recurrence. See [server operations](references/server-runbook.md) for recovery and custom paths.
