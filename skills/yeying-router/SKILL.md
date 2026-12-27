---
name: yeying-router
description: Review official AI provider model catalog changes in YeYing Router, prepare and verify idempotent catalog migrations, then publish a PR through yeying-github. Use for scheduled catalog discovery or requested provider model, price, capability, endpoint, and lifecycle updates.
---

# YeYing Model Catalog Maintenance

Use this Skill in a YeYing Router source checkout to verify provider catalog facts and prepare a reviewable migration. Read [the catalog contract](references/router-catalog-contract.md) before editing Router files. For installation see [English](README.md) or [中文安装与定时运行](README_CN.md), then [server operations](references/server-runbook.md).

## Workflow

1. Confirm the checkout is the intended Router repository and inspect its Git remotes and current branch. Scheduled runs must use a clean, isolated `main` checkout configured for the contributor fork workflow. Do not work in the production process directory or use production database credentials.
2. Read `docs/business/模型渠道/供应商规范.md` and `docs/business/模型渠道/模型目录更新请求模板.md`. Read the latest relevant file in `docs/business/模型渠道/模型目录核验记录/`. Read `渠道规范.md` when an endpoint or channel-discovery claim may affect its interpretation.
3. Build the provider inventory from the current merged catalog, baseline data, and registered incremental snapshots. The controller supplies the exact required IDs for the current cycle. By default that is the full inventory. With `provider_rotation: weekly` it is one day's group. Search only the assigned providers. Search results identify pages to inspect. They are not final evidence. Verify each model ID, lifecycle, price, price condition, capability, modality, and endpoint claim against an accessible provider-owned website, API, console, or official announcement. Record the URL, access time, and exact scope of the evidence. If a fact or provider cannot be verified, leave it unresolved and do not encode it as zero or as an official fact.
4. Compare verified facts with the current merged provider catalog and recent verification records. Separate official provider facts from channel discovery results, runtime tests, and operator configuration. A model-list response proves only the documented categories, endpoints, pagination, account access, and completeness of that response. A `no_change` result applies only to the assignment and requires complete coverage, queries, source URLs, and check times for that group. Missing evidence for an assigned provider means `blocked` and publishes no candidate.
5. Prepare an incremental provider catalog snapshot and a new unique versioned migration. Follow the current snapshot loader and migration-runner pattern. Never rewrite an already applied migration or baseline. Keep the migration idempotent and limited to provider-owned catalog facts.
6. Add or update focused tests for the catalog data and migration behavior. Check version uniqueness, repeated execution, price units and components, endpoint and tag normalization, lifecycle fields, and the boundary that channel and group settings remain unchanged.
7. Add a dated verification record under `docs/business/模型渠道/模型目录核验记录/` using `模型目录更新请求模板.md`. Update `docs/README.md` when the record needs a new index entry.
8. Run the Router checks named in the request template, including `go test ./internal/admin/model`, and any broader checks affected by code changes. Inspect the complete diff and report evidence, validation results, and unresolved facts.
9. For an authorized interactive delivery, when evidence is complete and checks pass, commit the scoped change and create or update the Router pull request through `yeying-github`. Do not merge it, deploy it, run migrations against production, or change production channel and group settings. If no verified change exists, publish no empty PR.

## Scheduled execution

The installed Skill provides [the config template](assets/catalog.json.example), `scripts/catalog_cycle.py` and `scripts/catalog-scheduled.sh [config] [--dry-run]`. Run `python3 scripts/catalog_cycle.py doctor`, rehearse with `run --dry-run`, then inspect `status`. Use `--config <file>` before the subcommand to override `~/.config/yeying/router/catalog.json`. Each invocation exits after one cycle. Only the host operator configures a scheduler.

When invoked inside the scheduled controller, never launch another cycle, edit Git metadata, access credentials, commit or publish. Follow the [result schema](schemas/cycle-result.schema.json). In rehearsal stop after discovery and report `candidate_found`, `no_change` or `blocked`. In a live cycle prepare only the incremental snapshot, loader, migration, provider tests, dated record and docs index. Inspect the full proposed difference, including new files. Leave the candidate unstaged and report `prepared` with the version, provider IDs, models and evidence. The controller runs the required Go test in isolation, commits, runs preflight, invokes `yeying-github` and verifies the published head. An incomplete scan or failed verification must never trigger delivery. A partial GitHub write requires reconciliation against the actual fork and PR.
