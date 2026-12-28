# Router Provider Catalog Contract

Read the current Router documents and code before changing this summary. The Router checkout is authoritative when implementation details have moved.

## Required project documents

- `docs/business/模型渠道/供应商规范.md` defines provider-owned facts, supported tags and endpoints, lifecycle states, and the separation from channel and group configuration.
- `docs/business/模型渠道/渠道规范.md` defines upstream directory coverage and channel-owned state.
- `docs/business/模型渠道/模型目录更新请求模板.md` defines evidence, pricing, compatibility, migration, validation, and report requirements.
- `docs/business/模型渠道/模型目录核验记录/` contains dated source checks and implementation examples. Read the latest relevant provider records before researching.
- `docs/README.md` links to model catalog verification records.

## Current code shape

The provider catalog data is embedded from JSON and upserted into the provider model tables by versioned migrations. Confirm the current paths and signatures in the checkout. Recent code uses these locations:

| Responsibility | Router path |
| --- | --- |
| Incremental provider catalog data | `internal/admin/model/provider_catalog_refresh_YYYYMMDD.json` |
| Snapshot embeds and merge order | `internal/admin/model/provider_migration_snapshot.go` |
| Versioned migration registration | `internal/admin/model/migration_runner.go` |
| Provider catalog data types and normalization | `internal/admin/model/provider_model_defaults.go` and `provider_migration_data.go` |
| Catalog and migration tests | `internal/admin/model/provider_catalog_refresh_YYYYMMDD_test.go` and related tests |

Incremental catalog files are merged over the baseline snapshot. A repeated model entry is a full replacement of that model's prior entry, so include every field that must remain in the resulting record. Add a unique embed and merge entry for each new incremental file. Register a unique migration version that upserts only the affected provider IDs. Never alter an already released migration to carry new catalog facts.

## Evidence rules

Search results are leads. Final catalog facts require first-party evidence from the provider's public website, official API, official console, or official announcement. For each claim, record a direct URL, verification time, and the exact scope covered by the page or API.

Do not treat one model-list endpoint as a complete provider catalog unless its documented and observed coverage includes the target product category and endpoint, all pages were read, and the response was parseable and complete. An absent item from a partial, inaccessible, filtered, or scope-unknown list is unknown.

Keep provider facts separate from these observations:

- A channel's current upstream model-list response.
- A channel endpoint's runtime test result.
- An operator's model selection, alias, endpoint enablement, or pricing override.
- A group model or route selection.

The supplier catalog describes official provider model ID, lifecycle, model shape, supported endpoint range, capabilities, official prices, and documented price components. Unknown price is not zero. A floating `latest` alias is not a stable catalog model ID. Use `active` or `deprecated` according to the supplier's official lifecycle evidence. A deprecated model remains represented and is not deleted by a catalog migration.

When a provider publishes regional or time-dependent prices, store the provider's exact region in the component condition as `region=<provider-region>`. Store a documented peak or off-peak label as `time_window=peak` or `time_window=off_peak`. A recurring local schedule uses the provider's IANA time zone, `HH:mm` start and end, and optional `days_of_week` values from `mon` through `sun` in the component `price_window` object. Time windows are left-closed and right-open. An end earlier than a start crosses midnight, with weekdays applied to the local start date. A documented effective date range uses `effective_from` and `effective_until` in `YYYY-MM-DD` form. Omit unknown schedule facts and report them as unresolved in the verification record. Do not substitute the Router host's time zone, a channel adapter region, or a guessed default.

One component condition represents the current verified tariff for that condition. Update it with a new catalog migration when the provider changes the tariff. Keep verification records as the history of evidence. These fields are provider catalog metadata and are currently exposed for maintenance and review. They do not affect Router's request precharge or user settlement until the separate group-sale and procurement-cost boundary is implemented.

## Write boundary

A provider catalog migration may add or update provider and provider-model official facts. It must not enable or disable channel models or endpoints, change channel mappings or prices, delete channel data, or alter group models and routes. Preserve all manually managed channel and group state.

If verified provider facts expose a missing Router protocol adapter, endpoint implementation, or usage/pricing semantics, record that compatibility gap. Do not claim that adding a provider catalog row makes an unsupported route usable. Keep a separately designed adapter change out of the catalog-only migration unless the request explicitly includes it.

## Validation

For each catalog change, cover:

1. Normalized model ID, type/tag shape, status, endpoint range, and official source URL.
2. Input/output default prices, unit and currency, plus every applicable conditional price component. For regional or time-dependent prices, verify the exact region, time-window label, local schedule, time zone, weekdays, and effective dates against the cited official source.
3. Snapshot loading and merge behavior.
4. Migration idempotency by applying the new migration at least twice to a temporary test database.
5. The no-channel/no-group-write boundary.
6. The required `go test ./internal/admin/model` command and additional affected package tests.

The verification record must state the migration version, changed providers/models, source URLs and timestamps, test commands and results, and unresolved compatibility or pricing assumptions.
