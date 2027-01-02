# Router catalog server operations

Follow the [installation guide](../README.md) or [中文安装手册](../README_CN.md) for the initial checkout, account permissions and cron entry. The Skill is self-contained. Run one scheduler per configuration and keep its checkout dedicated to this task. The process needs no production database, deployment access or notification webhook.

## Search gateway

Sign in with the service account's Codex login flow. Configure an existing search-capable MCP gateway in that account's `$CODEX_HOME/config.toml` (default `~/.codex/config.toml`). Use the actual server name for `search_mcp_server` in the [private JSON](../assets/catalog.json.example). A search result identifies pages to read. Provide a page reader as well if the gateway only returns snippets.

For example, the following Codex settings use Brave Search with a separate Fetch tool. Install Node.js with npx and Python with uvx, review the packages and pin versions for the deployment. Supply `BRAVE_API_KEY` from the service account's private environment before running Codex. The [Brave dashboard](https://api-dashboard.search.brave.com/login) issues keys. The controller JSON, prompt and cron entry should never contain a key.

```toml
[mcp_servers.brave-search]
command = "npx"
args = ["-y", "@brave/brave-search-mcp-server", "--transport", "stdio"]
env_vars = ["BRAVE_API_KEY"]
enabled = true

[mcp_servers.fetch]
command = "uvx"
args = ["mcp-server-fetch"]
enabled = true
```

In this example set `search_mcp_server` to `brave-search`. For scheduled execution with environment credentials, provide them via the host's credential manager or a service-account-owned `0600` file such as `~/.config/yeying/router/gateway.env` with the required exports. Use the same environment in the rehearsal and cron. With Bash, prepend `. "$HOME/.config/yeying/router/gateway.env" &&` to the wrapper invocation in the example cron command. Only source a trusted file. Cron does not read interactive shell profiles. Private files and the dedicated account limit access to trusted service processes. Codex workspace policies alone do not isolate every readable host file.

```bash
export CODEX_HOME="$HOME/.codex"
codex login status
codex mcp list --json | python3 -c 'import json,sys; print([(s["name"], s.get("enabled")) for s in json.load(sys.stdin)])'
```

`doctor` checks the enabled name and reports the transport. Confirm the tools are callable from non-interactive Codex by inspecting a rehearsal. Verify the queries, direct provider URLs and timestamps in the receipt. Reconcile the scanned IDs with Router's embedded baseline and incremental snapshots. The controller checks coverage and evidence structure. A maintainer reviews whether the claims match the official pages.

## Single-run commands

Run these from any directory. The optional first wrapper argument is a private JSON path. Omitting it uses `~/.config/yeying/router/catalog.json`. Use the same account and paths as cron.

```bash
skill="$HOME/.codex/skills/yeying-router"
config="$HOME/.config/yeying/router/catalog.json"
python3 "$skill/scripts/catalog_cycle.py" --config "$config" doctor
python3 "$skill/scripts/catalog_cycle.py" --config "$config" plan
bash "$skill/scripts/catalog-scheduled.sh" "$config" --dry-run
python3 "$skill/scripts/catalog_cycle.py" --config "$config" status
```

Rehearsal invokes the model in read-only mode against a temporary clone of local `main`. It writes private receipts without fetching, committing or calling GitHub delivery. Confirm the configured checkout represents the intended local catalog.

In [weekly mode](../README.md#weekly-coverage), inspect `provider_plan.selected` against the receipt's scanned IDs and sources. A week is complete only when successful live receipts cover all seven assignments. A group with no providers skips the model and writes a `skipped` receipt. Review any `removed` or `deferred` IDs. Weekly delivery requires the new snapshot and the single appended main migration to match the reported changed providers. Use a direct `upsertProviderMigrationProvidersWithDB` call with literal IDs. Leave the previous migrations intact.

For host-specific coverage, configure `provider_scope` as described in [provider scope and dual-host operation](provider-scope-and-dual-host.md). `doctor` and `plan` validate IDs against the current local catalog before a cycle. Compare their scope digest with the cycle receipt when checking deployments. A weekly state file is bound to its original scope for that week. If a host already has weekly state from an earlier installation or a different scope, give that controller a fresh `state_dir` before enabling the new assignment. Keep each host's state directory and lock file separate even when both publish through the same contributor fork. When moving state, update any wrapper, Git `includeIf.gitdir` rule, sandbox mount or report reader tied to the previous runs directory. Check the scheduler's time zone. On a UTC cron daemon with no `CRON_TZ` support, use 03:00 UTC for 11:00 Shanghai and 15:00 UTC for 23:00 Shanghai.

For an authorized live run execute `bash "$skill/scripts/catalog-scheduled.sh" "$config"`. The equivalent direct entry is `python3 "$skill/scripts/catalog_cycle.py" --config "$config" run`. It refreshes both remotes in an independent clone, fast-forwards to the contributor's current `origin/main` and prepares at most one candidate. The original checkout and its refs stay intact. Set Git identity at account level so the temporary clone inherits it.

The controller checks changed paths and test receipts, then runs `go test ./internal/admin/model` in bubblewrap with loopback, a read-only repository, an offline module cache and temporary build storage. The [test hosts fixture](../assets/offline-test.hosts) resolves the mocked DeepSeek request inside the test namespace only. The test timeout is 600 seconds in addition to the configured Codex limit. Keep the service account's Go cache current with `go mod download` in a reviewed checkout when dependencies change. Ensure there is enough temporary storage for a clean build.

Only the controller commits and runs `yeying-github` preflight, API preview, delivery and PR status verification. The API can recreate the commit. Check the tested tree and the final fork/PR head. An open or draft PR remains subject to maintainer review and CI. Never merge, release Router or run a production migration from the scheduled job.

## Receipts and recovery

Under `state_dir`, `latest.json` summarizes the last finished run. Each `runs/<run_id>/` contains a private `receipt.json` plus Codex output, the model result and, when applicable, `go-test.log`, `preflight.json` and `pr-status.json`. The controller retains the configured number of completed runs. Rotate `scheduler.log` separately. Keep private logs off public PRs.

| Exit | Outcome | Action |
| --- | --- | --- |
| 0 | `no_change` or rehearsal `candidate_found` | Review source coverage. No PR was published |
| 0 | `pr_ready` | Inspect the PR URL, recorded head, tests and CI |
| 0 | `skipped` | A lock conflict preserves prior status. An empty group writes a new receipt with no model invocation |
| 2 | `blocked` or configuration error | Resolve the blocker or fix the config path and permissions. Early errors may precede receipt creation |
| 1 | `failed` | Inspect the private receipt and logs before retrying |

A failed cycle discards the temporary checkout. After scope checks, the run directory retains `candidate.patch` for review even if tests or GitHub fail. Git fetches get up to three attempts. If `delivery_attempted` is true, check the fork and any existing PR first. A push may have succeeded before an API or status check failed. Reconcile that commit through `yeying-github` before scheduling another delivery. Do not reset the contributor branch or create a duplicate migration.

To suspend recurrence, remove the single entry using the service account's `crontab -e`. This preserves state, the current invocation and any PR. After changing the installation, run `python3 -m unittest discover -s tests -v` from the Skill directory, repeat the rehearsal and inspect the first scheduled receipt.
