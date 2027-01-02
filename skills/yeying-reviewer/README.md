# yeying-reviewer

[中文](README_CN.md) · [Design](../../docs/REVIEWER_PROPOSAL.md) · [Attribution](references/upstreams.md)

Run scheduled reviews on one trusted host. The controller discovers open pull requests against each configured upstream branch, including unsolicited fork PRs. It sends a bounded diff to one approved Codex or Claude client, verifies findings in a separate pass and rechecks previous P0/P1 issues. The controller owns GitHub decisions. Read-only by default.

| Result | Formal review and check | Next action |
| --- | --- | --- |
| Independently reproduced and verified P0 or P1 | REQUEST_CHANGES and failure | Wait for a new revision |
| No pending findings and only P2 or no findings | APPROVE and success | Keep suggestions and separately evaluate merge requirements in merge mode |
| Missing evidence, client failure or uncertainty | Withhold approval. Publish action_required when authorized and still current | Investigate or retry next tick |

P0 covers serious financial, data, access or availability incidents. P1 covers significant bugs, regressions and clearly missing critical verification. P2 suggestions are nonblocking. Feedback includes location, trigger, evidence, impact and a proposed fix. When conversations must be resolved or rule access is unavailable, P2 suggestions appear in the summary with links.

### Configuration

Install this directory at `$HOME/skills/yeying-reviewer` on a dedicated Linux or macOS host with Python 3.11+, OpenSSL, Docker, an independent [GitHub App](https://docs.github.com/apps/creating-github-apps) and an approved model gateway. The operator needs Docker access. No target repository checkout is required.

```sh
cd "$HOME/skills/yeying-reviewer"
umask 077
mkdir -p "$HOME/.config/yeying-reviewer"
cp -n assets/reviewer.toml.example "$HOME/.config/yeying-reviewer/reviewer.toml"
docker build -t reviewer-client:local assets
docker image inspect reviewer-client:local --format '{{.Id}}'
docker network create --driver bridge --internal --subnet 172.28.0.0/24 reviewer-internal
docker network connect --ip 172.28.0.2 reviewer-internal reviewer-gateway
```

The last command assumes an existing trusted gateway container named `reviewer-gateway`. Choose a free private subnet. Restrict host port access and attach only the gateway to this network. Allow only the authorized models and streaming endpoints, `POST /v1/responses` for Codex and `POST /v1/messages?beta=true` for Claude. Support structured output. Replace the placeholder credential at the gateway, store provider secrets there, use TLS for upstream connections and disable request body logging and arbitrary forwarding. Only pin inspected images. Clients run without host mounts as an unprivileged user with a read-only root, temporary workspace and 300-second deadline per pass.

`--config PATH` takes precedence over `~/.config/yeying-reviewer/reviewer.toml`. Personal GitHub and client logins are ignored. Use mode 600 for this file and the private key downloaded from App settings. Replace all [example](assets/reviewer.toml.example) values. Each `[[repositories]]` authorizes one repository and target branch.

| Fields | Source and defaults |
| --- | --- |
| name, id, base_branch | Required upstream owner/repo, numeric repository ID and exact branch. Verify through the GitHub repository API |
| auth | Defaults to app. Explicit public mode accepts anonymous GET requests in dry_run only and rejects App credentials and protection access |
| app_id, installation_id, bot_id, key | App mode requires the App settings ID, repository installation ID, numeric ID from `GET /users/APP-SLUG[bot]` and key path supporting `~` |
| mode, read_protection | Defaults are dry_run and false. review publishes reviews and checks. merge separately enables merging. Rule access requires Administration read |
| engine, model, image | Required codex or claude, authorized model name and immutable local sha256 image ID. No cross-provider fallback |
| network, gateway_name, gateway_ip, gateway_port | Required dedicated internal bridge, gateway container name, static IPv4 address and HTTP port |
| policy, rules, max_bytes | Required policy version, optional file paths read at the base SHA (default empty) and maximum full prompt size (default 96000 bytes) |
| checks, merge_method | Check name to numeric GitHub App ID map, empty by default. Merge requires a nonempty map covering required checks. The reviewer's check is included automatically. Default squash, also supports merge and rebase |

Install the App only on approved repositories with no protection bypass. Grant Metadata, Contents, Pull requests, Checks and Commit statuses read. For review grant Pull requests and Checks write. Merge also requires Contents write and `read_protection = true`. The controller requests a separate Contents write token only for the merge step. Never use the contributor's identity to approve their PR.

#### Public repository trial

Set `auth = "public"` for the repository in the example and remove app_id, installation_id, bot_id and key. Keep `mode = "dry_run"` and `read_protection = false`. This limits access to public repositories without any GitHub credentials, GraphQL calls or writes. Anonymous quotas are shared by outgoing IP. Start with one repository every 15 minutes and adjust based on open PR counts and rate limits. Use a separately authorized App for private repositories or publication.

If authorized to use the community Router, run the [optional Codex relay](assets/router_gateway.py) as `python3 -I router_gateway.py INTERNAL_IP PORT MODEL` inside a dedicated gateway container. Supply the Router credential on the first line of standard input. Use a read-only filesystem and bind the internal network address without exposing host ports. Attach only the gateway to a separate controlled egress network. It forwards text streams for a single model to `https://router.yeying.pub/v1/responses` and removes client tool declarations. Keep credentials out of arguments, images and review containers. Verify access to the chosen model in the account's catalog before running.

### Verification and human review

The verifier must consider a counterexample and explain its evidence. Agreement between models alone leaves P0/P1 candidates pending human verification. With pending items and no independently proven blocker, the controller records `PENDING` and withholds formal review and merge. If a proven blocker also exists, it publishes only confirmed findings and preserves the pending list locally.

| Optional configuration | Behavior |
| --- | --- |
| `[repositories.verifier]` | Defaults to a fresh session with the primary client. Specify engine, model, image, network, gateway_name, gateway_ip and gateway_port together to authorize a second Codex model or Claude. Both services must be approved for this data. Failure stops the review without fallback |
| `batch_bytes` | Default 0 for one group. A positive value groups whole files by serialized byte size in order, up to eight groups. Rules, inventory, patches and verification inputs must still fit max_bytes per call. Missing files, critical dependencies or stale versions prevent approval |
| `contracts` | Defaults to empty. Up to 20 operator-defined data checks with path, a key array for nested fields, scalar equals and severity. Use non-sensitive public values only. See the [example](assets/reviewer.toml.example) |

Independent automated evidence currently covers JSON and TOML regressions. The controller reads immutable merge-base and head blobs and checks whether a previously satisfied constraint has stopped holding because of a missing path, field, type or value change. A model disagreement requires human review. No PR code or model-supplied commands run. Other business logic claims need manual reproduction. With no contracts, all model-only blockers require human verification.

In `status`, counts covers confirmed findings only. Inspect manual_count separately. Use the full version from status to read the private receipt. Maintainers verify triggers, counterexamples and observations on the original PR. A new revision rechecks unresolved issues. Repeated polling cannot publish pending findings. Diagnostics for incomplete reviews remain separate from reusable results.

```sh
python3 scripts/reviewer.py explain --repo example-org/sample --number 7 --version "$VERSION"
```

### Operations and recovery

```sh
python3 scripts/reviewer.py doctor --dry-run
python3 scripts/reviewer.py preview --repo example-org/sample --number 7
python3 scripts/reviewer.py run --dry-run
python3 scripts/reviewer.py status
python3 scripts/reviewer.py recover --repo example-org/sample --number 7
python3 -m unittest discover -s tests -v
```

`doctor` checks App and repository identity, discovery and client startup. `preview` prints one proposed review. `run` performs one pass using configured modes. Both preview modes send material to the approved model. `--dry-run` can only reduce permissions. Exit 0 indicates a completed pass, 1 a pending gate or failure, and 2 a configuration or startup error.

Once authorized, add this entry to the service user's crontab. Include Python, OpenSSL and Docker in the cron PATH and rotate private logs.

```cron
*/5 * * * * umask 077 && cd "$HOME/skills/yeying-reviewer" && python3 scripts/reviewer.py run >> "$HOME/.config/yeying-reviewer/run.log" 2>&1
```

- `state/receipts.sqlite` beside the config stores private receipts, intents and audit events. A local lock serializes each PR. `status` filters the last 100 events showing revision, model, available session IDs, counts and GitHub results. Keep code and receipts private.
- Base, head, merge base, diff digest, policy, client and model bind a review. CI-only changes reuse valid results. Timeouts trigger reconciliation on the next run. `recover` reads the remote state without publishing. Keep the database intact and investigate ambiguous results. Fix explicit permission refusals before retrying. Server rate limits pause polling.
- Complete every bounded group before reaching a verdict. Missing text patches may be rebuilt from immutable GitHub contents. Oversize, binary, metadata-only or inconsistent changes require human review. Check sources, approvals, owners, discussions, conflicts and branch rules gate merging. Direct merging requires strict synchronization and an up-to-date base. GitHub validates merge groups in its native queue. The controller tracks entries until a merge receipt is available. Unattributed legacy statuses, unconfigured requirements and name collisions block automatic merging.
- Roll out read-only, then review, then merge per repository. Verify real model quality, fork approvals and check visibility, stale approval dismissal, concurrency and queue checks in an authorized test repository first. Avoid requiring PR-only checks on merge groups. To stop, suspend cron, revert to dry_run, revoke credentials, retain the audit and inspect outstanding queue entries separately.
