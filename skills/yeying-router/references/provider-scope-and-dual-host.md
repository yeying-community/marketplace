# Provider scope and dual-host operation

## Purpose

Two scheduled `yeying-router` installations can maintain disjoint parts of the Router provider catalog. Each installation has an explicit provider ID allowlist. The controller uses this scope for discovery assignments, result validation, catalog changes, tests and pull-request contents.

The initial deployment assigns domestic providers to `221.130.30.75:10022` and all non-domestic providers to `104.36.149.18:22`. Both installations use the contributor fork `liuppx/router` and submit changes to `yeying-community/router`.

## Configuration contract

`provider_scope` is an optional field in the private `~/.config/yeying/router/catalog.json` file. The configuration template omits it, preserving full-catalog behavior. Add the host's allowlist when that installation should own only part of the catalog.

```json
{
  "provider_rotation": "weekly",
  "provider_scope": [
    "bailian", "baidu", "deepseek", "hunyuan", "minimax",
    "moonshot", "stepfun", "volcengine", "zhipu"
  ]
}
```

A configured array must be non-empty, contain unique canonical provider IDs, and refer only to providers present in the current Router catalog. IDs use lowercase letters, digits, periods, underscores and hyphens, with a letter or digit first. The controller checks this field during `doctor`, `plan` and each cycle before invoking Codex. A malformed, duplicate or missing ID returns a clear configuration error.

If `provider_scope` is omitted, the full current inventory remains eligible. With `provider_rotation: "all"`, every configured ID is assigned on each cycle. With `provider_rotation: "weekly"`, the existing allocator divides only the configured IDs among the seven Shanghai calendar days. The scope stays fixed for the cycle. Provider IDs added to Router are not assigned to a scoped host until its allowlist is updated.

`doctor` and `plan` report whether a scope is configured, its IDs, its SHA-256 digest, and the count of unassigned catalog providers. Each receipt and `status` record the same scope and digest along with the selected IDs. The digest is calculated from sorted provider IDs and can be used to compare host assignments without exposing credentials.

Weekly state is stored under `state_dir/provider-week.json`. It records the provider IDs and digest used to create that week's groups. A scope change during the week, or state created before scope tracking existed, stops the cycle. Set a new private `state_dir` when first enabling a scope on an installation with existing weekly state. Keep state and lock paths separate for each host and for any additional controller configuration on one host.

## Initial provider assignments

The assignments below cover the 22 providers in the Router catalog checked for this rollout. The lists are disjoint and their union covers that inventory. Operators own these classifications and should review future providers before adding them to a host.

| Host | Provider IDs |
| --- | --- |
| Domestic, `221.130.30.75:10022` | `bailian`, `baidu`, `deepseek`, `hunyuan`, `minimax`, `moonshot`, `stepfun`, `volcengine`, `zhipu` |
| Non-domestic, `104.36.149.18:22` | `amazon-nova`, `anthropic`, `assemblyai`, `black-forest-labs`, `cohere`, `deepgram`, `google`, `meta`, `mistral`, `openai`, `perplexity`, `voyageai`, `xai` |

The controller validates each allowlist against its fetched Router catalog. It does not infer domestic status from an endpoint, local time, server location or `ChannelConfig.Region`. If a provider is removed from Router while it remains configured, the host stops until its operator reconciles the allowlist.

Add these host-specific fields to the common configuration template. Preserve the other fields in that template and use different `router_repo`, `state_dir` and `lock_file` paths on each host.

Machine 1 configuration fields

```json
{
  "provider_rotation": "weekly",
  "provider_scope": [
    "bailian", "baidu", "deepseek", "hunyuan", "minimax",
    "moonshot", "stepfun", "volcengine", "zhipu"
  ],
  "state_dir": "~/.local/state/yeying/router-catalog-domestic",
  "lock_file": "~/.local/state/yeying/router-catalog-domestic/catalog-cycle.lock"
}
```

Machine 2 configuration fields

```json
{
  "provider_rotation": "weekly",
  "provider_scope": [
    "amazon-nova", "anthropic", "assemblyai", "black-forest-labs",
    "cohere", "deepgram", "google", "meta", "mistral", "openai",
    "perplexity", "voyageai", "xai"
  ],
  "state_dir": "~/.local/state/yeying/router-catalog-nondomestic",
  "lock_file": "~/.local/state/yeying/router-catalog-nondomestic/catalog-cycle.lock"
}
```

Merge these configuration fragments into each host's private JSON file. `router_repo`, credentials, search MCP server and the remaining required fields still come from the common template. The hosts use separate private credentials and state. Do not copy Codex, gateway or GitHub credentials between machines.

## Scope enforcement and evidence

The prompt identifies the host scope and digest for context. Only the selected IDs are assigned for discovery. For a complete result, every assigned ID must be scanned, and each scanned provider must have source coverage. A result containing a scanned provider outside the assignment is rejected. Search queries and source URLs are checked for explicit IDs of other catalog providers, including domain labels. A `no_change` result applies only to the selected group and requires complete evidence for that group.

In summaries, evidence claims and added verification-record lines, the controller recognizes limited compatibility and retirement wording. For example, a Hunyuan claim may say `支持 OpenAI Chat Completions、OpenAI Responses 和 Anthropic Messages`, and a Baidu retirement notice may say `建议迁移至 DeepSeek-V4.1-Flash`. The controller preserves the original text and checks the remaining references on the same line. These phrases do not authorize searches, citations or changes for another provider. Review the actual source pages for aliases and ambiguous names.

For prepared changes, changed provider IDs must be within the configured scope and the selected daily group. The new snapshot and appended literal migration must both name exactly the changed provider IDs. Added Go test lines are checked without the prose exceptions. The controller stages only the expected snapshot, loader, migration, provider tests, dated verification record and docs index.

The generated Router migration remains an ordinary reviewable catalog migration. It does not run on a production database. The controller does not change production channel settings, group routing, model enablement or a running Router service.

## Shared fork and schedules

Both hosts use `liuppx/router:main` as `origin` and `yeying-community/router:main` as `upstream`. Keep independent private state and lock paths on each host so weekly assignments and receipts cannot overwrite one another. Schedule the non-domestic host at 11:00 and the domestic host at 23:00, both in `Asia/Shanghai`.

The 12-hour gap reduces normal contention. It does not coordinate manual runs or guarantee that a long cycle cannot overlap another invocation. Each host has a local nonblocking lock. Both installations update the same upstream Router pull request from `liuppx/router:main`. The assignment restricts the new commit. An open PR can contain earlier catalog commits from the other host.

Before publishing, the GitHub API delivery path verifies that the live fork head still equals the fetched `origin/main` tracking ref. It creates commits with the observed remote parent and updates the branch with `force: false`. If another host advances the fork between the check and update, GitHub rejects the non-fast-forward update. The scheduled controller preserves the candidate and receipt for reconciliation. Never force-push or blindly retry. First inspect the current fork head and open Router PR, then refresh the checkout and decide whether the candidate remains valid.

Review the exact current PR head after each delivery. A successful receipt from one host does not prove that a later host's commit was included or passed CI.

## Rollout and recovery

1. Reconcile any previous receipt with `delivery_attempted: true` against the live fork head and upstream PR before another delivery. Preserve the old `candidate.patch` until that check is complete.
2. Install the same merged Marketplace Skill version on both hosts. Do not copy private Codex, search or GitHub credentials between machines.
3. Configure and validate the domestic scope on machine 1. Keep its scheduler paused until `doctor`, `plan` and a read-only rehearsal show domestic IDs only.
4. Prepare machine 2's service account, Codex authentication, official-document search and page-reading MCP tools, GitHub credentials and test isolation. Configure the non-domestic scope and keep its scheduler paused until the same checks pass.
5. Enable the non-domestic 11:00 schedule and domestic 23:00 schedule after their host-local rehearsals pass. Inspect the first live receipt and PR from each host.
6. If a scope mismatch, removed provider, stale remote head, overlap, incomplete evidence or GitHub error occurs, pause the affected schedule, retain its private receipt and candidate, and reconcile GitHub before retrying.
