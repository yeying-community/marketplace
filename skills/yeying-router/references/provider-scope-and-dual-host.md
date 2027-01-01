# Provider scope and dual-host operation

## Purpose

Two scheduled `yeying-router` installations can maintain disjoint parts of the same Router provider catalog. Each installation owns an explicit provider ID allowlist. Provider scope limits discovery, evidence collection, candidate changes, tests, and the resulting pull request.

The first deployment assigns domestic providers to `221.130.30.75:10022` and all non-domestic providers to `104.36.149.18:22`. Both installations use the contributor fork `liuppx/router` and submit changes to `yeying-community/router`.

## Configuration contract

The implementation must add the following contract to the private configuration and validate it before planning or invoking the model.

`provider_scope` is an optional field in `~/.config/yeying/router/catalog.json`.

```json
{
  "schema_version": 1,
  "provider_rotation": "weekly",
  "provider_scope": [
    "bailian", "baidu", "deepseek", "hunyuan", "minimax",
    "moonshot", "stepfun", "volcengine", "zhipu"
  ]
}
```

The configured array must be non-empty, contain unique canonical provider IDs, and refer only to providers in the current Router catalog. The controller must report a clear configuration error if an ID is malformed, duplicated, or missing from the catalog. A removed provider must be reconciled by an operator before another cycle can publish.

If `provider_scope` is omitted, existing installations retain their current full-catalog behavior. With `provider_rotation: "all"`, a configured host handles all IDs in its scope each cycle. With `provider_rotation: "weekly"`, the rotation algorithm divides only the scoped IDs among the seven Shanghai calendar days. It keeps its existing balance rules within that scope. The scope does not change during a running cycle.

Provider ID is the stable scope key. Country or region is not inferred from an endpoint, local time, server location, or `ChannelConfig.Region`. Operators maintain the domestic and non-domestic assignments as reviewed configuration. A provider added to Router is not implicitly added to either host. Classify it and update the responsible allowlist before it becomes part of scheduled coverage.

## Initial provider assignments

The assignments below cover the 22 providers in the Router catalog checked for this rollout. The two lists are disjoint.

| Host | Provider IDs |
| --- | --- |
| Domestic, `221.130.30.75:10022` | `bailian`, `baidu`, `deepseek`, `hunyuan`, `minimax`, `moonshot`, `stepfun`, `volcengine`, `zhipu` |
| Non-domestic, `104.36.149.18:22` | `amazon-nova`, `anthropic`, `assemblyai`, `black-forest-labs`, `cohere`, `deepgram`, `google`, `meta`, `mistral`, `openai`, `perplexity`, `voyageai`, `xai` |

The implementation must compare every configured ID with the inventory before planning. The plan and weekly groups may contain only IDs from that host's configured scope. If these two initial configurations are reviewed together, their union must equal the 22-provider inventory and their intersection must be empty.

## Scope enforcement and evidence

The implementation must pass selected IDs to the scheduled agent as the complete provider assignment for that cycle. It must reject a result if scanned providers, provider-specific evidence, changed providers, snapshot entries, migration entries, or newly added or changed provider-specific test assertions contain an ID outside the assignment. Such a result is `blocked`, and GitHub delivery is not attempted.

Each run receipt must record the configured scope, selected IDs, rotation date and a deterministic digest of the sorted scope. `plan`, `doctor`, and `status` must expose enough scope information to identify the active host assignment without printing credentials. A no-change result is valid only for the selected IDs whose evidence is complete. It does not claim that the other host's providers were inspected.

The generated Router migration remains an ordinary reviewable catalog migration. It does not run on a production database. The controller never changes production channel settings, group routing, model enablement, or a running Router service.

## Shared fork and schedules

Both hosts use `liuppx/router:main` as `origin` and `yeying-community/router:main` as `upstream`. Keep independent private state and lock paths on each host so weekly assignment history and receipts cannot overwrite one another. On the same host, multiple configurations must also use different lock files and state directories.

Schedule the non-domestic host at 11:00 and the domestic host at 23:00, both in `Asia/Shanghai`. The 12-hour gap reduces normal contention. It does not coordinate manual runs or guarantee that a long-running cycle cannot overlap another invocation.

Before publishing, the GitHub API delivery path currently verifies that the live fork head still equals the fetched `origin/main` tracking ref. It creates commits with the observed remote parent and updates the branch with `force: false`. If another host advances the fork between the check and update, GitHub rejects the non-fast-forward update. The scheduled controller must preserve the candidate and receipt for reconciliation. Never force-push or blindly retry a failed delivery. First inspect the current fork head and open Router PR, then refresh the checkout and decide whether the candidate is still valid.

Both installations update the same upstream Router pull request from `liuppx/router:main`. Review the exact current PR head after each delivery. An earlier host's successful receipt does not prove that a later host's commit was included or passed CI.

## Rollout and recovery

1. Reconcile any previous receipt with `delivery_attempted: true` against the live fork head and upstream PR before another delivery. Preserve the old `candidate.patch` until that check is complete.
2. Install the same merged Marketplace Skill version on both hosts. Do not copy private Codex, search, or GitHub credentials between machines.
3. Configure and validate the domestic scope on machine 1. Keep its scheduler paused until `doctor`, `plan`, and a read-only rehearsal show domestic IDs only.
4. Prepare machine 2's service account, Codex authentication, official-document search and page-reading MCP tools, GitHub credentials, and test isolation. Configure the non-domestic scope and keep its scheduler paused until the same checks pass.
5. Enable the non-domestic 11:00 schedule and domestic 23:00 schedule after their respective host-local rehearsals pass. Inspect the first live receipt and PR from each host.
6. If a scope mismatch, removed provider, stale remote head, overlap, incomplete evidence, or GitHub error occurs, pause only the affected schedule, retain its private receipt and candidate, and reconcile GitHub before retrying.

### Machine 1 configuration

```json
{
  "provider_rotation": "weekly",
  "provider_scope": [
    "bailian", "baidu", "deepseek", "hunyuan", "minimax",
    "moonshot", "stepfun", "volcengine", "zhipu"
  ]
}
```

### Machine 2 configuration

```json
{
  "provider_rotation": "weekly",
  "provider_scope": [
    "amazon-nova", "anthropic", "assemblyai", "black-forest-labs",
    "cohere", "deepgram", "google", "meta", "mistral", "openai",
    "perplexity", "voyageai", "xai"
  ]
}
```
