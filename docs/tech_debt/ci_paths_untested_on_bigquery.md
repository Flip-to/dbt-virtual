---
status: paid
paid_by: Flip-to/dbt-virtual#PRNUM
area: ci
impact: medium
effort: m
bean: dbt-virtual-0041
---

# The paths a CI job uses have no BigQuery test

## What

`tests/test_dbt_bigquery_emulator_e2e.py` never runs `build --defer --state`, `--select state:modified+`,
`dbt-virtual dbt <args>`, `--vars` with a date window, two overlapping builds, or more than one dbt thread
(`threads: 1` in `tests/bq_emulator_project.py`). `gc` with real drops runs only through the macro harness, always
with `retention_days=0` (`scripts/run_emulator_e2e.py` step 18, `scripts/emulator_e2e_gap_steps.py`). No test on any
adapter starts an environment from a `base_environment` other than `prod`, which a persistent staging needs.

## Resolution (2026-12-28)

Each path has an emulator test in `tests/test_dbt_bigquery_emulator_e2e.py`: `--defer --state` with state selectors,
overlapping builds, a staging base with `--vars`, and here two dbt threads and `gc` with `retention_days` above zero.
Still without one: `dbt-virtual dbt <args>`, which has dbt-duckdb tests only.
The rest of this file describes the code at `b17e1b2`.

## Why it exists

The emulator tests follow the release lifecycle (staging, promote, rollback). CI use came later.

## Consequence

The probes of this review found three failures on these paths (`build_select_ignores_state_and_defer`,
`defer_blocked_by_other_env_table`, `concurrent_builds_share_unregistered_tables`) with every test green.
Removing the `retention_days` condition from `bigquery__find_orphan_tables_sql` in a scratch copy left the unit and
macro tests (205) and the whole of `scripts/run_emulator_e2e.py` green, so nothing would notice `gc` dropping tables
created a minute ago (2026-12-28).

## Fix

Add emulator tests with real dbt-bigquery for each path above, two threads included, and a `gc` test where
`retention_days` above zero keeps a fresh unreferenced table.

## Workaround meanwhile

Run `gc --dry-run` first and read the list. Keep each PR in its own `physical_schema`.
