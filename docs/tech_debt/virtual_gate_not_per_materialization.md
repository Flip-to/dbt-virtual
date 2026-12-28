---
status: open
area: routing
impact: medium
effort: s
bean: dbt-virtual-0041
---

# `virtual_env` cannot be limited to table and incremental models

## What

`is_virtual_node` (`src/dbt_virtual/fingerprint.py:125-138`, `macros/fingerprint/get_fingerprint.sql`) looks at the
`virtual_env` flag only. A folder-level `+virtual_env: true` also virtualizes the views, table functions,
functions and procedures below it. There is no setting to name the materializations that take part.

The code marker `TECH_DEBT(virtual_gate_not_per_materialization)` is not in place yet: the review that wrote this
file was not allowed to change package code (2026-12-28). Add it at both `is_virtual_node` with the fix.

## Why it exists

Views and routines were virtualized on purpose, so that a promotion moves a consistent set of objects.

## Consequence

A CI-only use that wants tables and incrementals needs `virtual_env=false` on every other model, and a new view
is virtualized by default when nobody remembers it. In the opposite direction, `dbt-virtual build` builds virtual
nodes only:

probe with dbt-duckdb, 2026-12-28: `dbt-virtual build --select "up v"`, where `v` is a view with `virtual_env=false`,
exits 0, builds `up` and never creates `v`; `--select v` alone also exits 0 and builds nothing.

## Fix

Add `vars.dbt_virtual.virtual_materializations` (default: all, today's behaviour), read by both `is_virtual_node`
implementations, with a parity test between them and a BigQuery emulator test of a project whose views stay plain.

## Workaround meanwhile

Set the flag per model or folder. It can be limited to one target, because dbt renders the config:
`+virtual_env: "{{ target.name == 'ci' }}"` gave `True` on the matching target and `False` on another, with the plain
table name there (probe with dbt-duckdb, 2026-12-28). Build the plain views in a second `dbt build` step, or use
`dbt-virtual dbt build`, which builds everything selected.
