---
status: open
area: lifecycle
impact: low
effort: s
bean: dbt-virtual-0041
---

# `gc --expire-env-days` is ignored when the project has several physical locations

## What

With `physical_schemas_by_location`, `virtual_gc` calls itself once per location and does not forward
`expire_env_days` (`macros/lifecycle/operations.sql:1326-1331`). The config key `expire_env_days` still applies,
because each inner call reads it, but the command-line value is dropped without a message.

The code marker `TECH_DEBT(gc_expire_env_days_ignored_multi_location)` is not in place yet: the review that wrote
this file was not allowed to change package code (2026-12-28). Add it at `operations.sql:1328` with the fix.

## Why it exists

The multi-location loop and the expiry flag were added separately; no test combines them (`grep expire_env_days
tests scripts`, 2026-12-28: `test_bq_ops_gaps.py`, `test_dbt_duckdb_expire_envs.py`, `emulator_e2e_gap_steps.py`).

## Consequence

Idle environments are not expired and their tables stay. Read from the code; not run.

## Fix

Forward `expire_env_days` in the loop, and check that `virtual_expire_envs` reads each location's registry rather
than the default one. Add a two-location test.

## Workaround meanwhile

Set `vars.dbt_virtual.expire_env_days` in the project instead of using the flag.
