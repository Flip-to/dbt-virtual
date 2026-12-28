---
status: open
area: ci
impact: medium
effort: s
bean: dbt-virtual-0041
---

# `dbt-virtual build` does not pass `--state` / `--defer` to its compile and `dbt ls`

## What

`build --defer --state <dir>` forwards both flags to the final `dbt build` only. The `dbt compile` that feeds the
fingerprints (`src/dbt_virtual/cli.py:524-529`) and the `dbt ls` that resolves `--select`
(`_selected_model_names`, `cli.py:635-666`) get neither. The `build` parser (`cli.py:1168-1196`) also has no
`--exclude`, `--indirect-selection`, `--fail-fast`, `--defer-state` or `--profiles-dir`.

The code marker `TECH_DEBT(build_select_ignores_state_and_defer)` is not in place yet: the review that wrote this
file was not allowed to change package code (2026-12-28). Add it at `_selected_model_names` with the fix.

## Why it exists

`build` was written around the plan (REUSE / SEED / FULL), not around dbt's state selection. The only test of the
two flags mocks dbt and checks the argument text of the final command (`tests/test_cli_and_macros.py:773-794`).

## Consequence

Probes, 2026-12-28:

- `build --select state:modified+ --defer --state <dir>` exits 1 with `Got a state selector method, but no comparison
  manifest`, on dbt-duckdb and on dbt-bigquery with the emulator. With `DBT_STATE=<dir>` in the environment the same
  command exits 0 (dbt-duckdb).

- A model that queries the warehouse while compiling (`run_query` on a `ref()`) and whose parent exists only in the
  deferred state fails in `build --defer` (exit 2, `Table with name up does not exist`), while a plain
  `dbt compile --defer --state` of the same project exits 0 (dbt-duckdb).
- `--select <name> --defer --state` works (dbt-duckdb and BigQuery emulator).

A Slim CI selection therefore cannot be moved to `dbt-virtual build` by changing the command name.

## Fix

Pass `--state` / `--defer` / `--defer-state` to all three dbt calls, add `--exclude` (to `dbt ls`) and the other
missing flags, and test `--select state:modified+ --exclude ... --defer --state` with real dbt on DuckDB and on the
BigQuery emulator.

## Workaround meanwhile

Set the dbt environment variables for the whole step (`DBT_STATE`, `DBT_DEFER`, `DBT_TARGET`,
`DBT_PROFILES_DIR`): every dbt child process inherits them. `--exclude` has no such variable. Or use
`dbt-virtual dbt build <any dbt args>`, which accepts all flags but never plans, so it never REUSEs a table.
