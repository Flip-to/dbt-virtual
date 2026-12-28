---
status: open
area: lifecycle
impact: medium
effort: s
bean: dbt-virtual-0041
---

# `drop-env` leaves the environment's candidate releases, so `gc` keeps their tables

## What

`virtual_drop_env` (`macros/lifecycle/operations.sql:1004-1081`) drops the schemas and deletes the
`_environments` pointers, but does not touch `_releases`. `find_orphan_tables_sql`
(`macros/adapters/dispatch.sql:866-902` on BigQuery) protects the last N releases of each environment, with no
check that the environment still exists. Only `virtual_expire_envs` (`operations.sql:1281-1316`) marks the
candidates of an environment as `expired`.

The code marker `TECH_DEBT(drop_env_keeps_candidate_releases)` is not in place yet: the review that wrote this
file was not allowed to change package code (2026-12-28). Add it at `virtual_drop_env` with the fix.

## Why it exists

The per-environment ranking was added so that busy PR candidates do not push prod's rollback targets out of
retention. Expiry learned to mark candidates; `drop-env` did not.

## Consequence

Probe on the BigQuery emulator (commit 241b0fc) with real dbt-bigquery, 2026-12-28: build one table in `pr_a`, then
`drop-env --env pr_a`, then `gc --retention-days 0 --retention-releases 1 --expire-env-days 1`:

- built without `--release`: the table is dropped;
- built with `--release pr9-sha`: `_releases` still says `candidate` and the table stays.

After `drop-env` the environment has no pointer left, so `gc --expire-env-days` cannot find it later either.
Every closed PR that built with `--release` (the pattern in `docs/guides/ci_cd_workflows.md`) keeps its last N
releases of tables in storage.

## Fix

In `virtual_drop_env`, mark the environment's `candidate` rows `expired` exactly as `virtual_expire_envs` does,
and add a BigQuery emulator step: build with `--release`, `drop-env`, `gc`, table gone.

## Workaround meanwhile

Build PR environments without `--release`, or skip `drop-env` and let `gc --expire-env-days N` do both, or drop
the whole dataset when each PR has its own `physical_schema`.
