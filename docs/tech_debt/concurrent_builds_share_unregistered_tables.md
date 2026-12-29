---
status: paid
paid_by: Flip-to/dbt-virtual#46
area: lifecycle
impact: high
effort: m
bean: dbt-virtual-0041
---

# Two builds of the same fingerprint can drop each other's table

## What

`seed_incremental_clones` (`macros/lifecycle/hooks.sql:303-311`) drops an incremental physical table that
exists but is not in the registry, on the assumption that "a previous run failed after seeding". Registry
rows are written by `flush_registry` in on-run-end (batched mode, the default), so a table another build is
still filling looks exactly like a leftover. `dbt-virtual build` takes no lock, and the lease in `_locks` is
per environment, so two environments never exclude each other.

## Resolution (2026-12-28)

Paid by a lease per physical table, `docs/decisions/20261228_build_leases_per_physical_table.md`; proven by
`test_two_overlapping_builds_never_drop_each_others_table` in `tests/test_dbt_bigquery_emulator_e2e.py`. Still not
covered: `--full-refresh`, `table` models and two builds of one environment at once. The rest of this file, line
numbers included, describes the code at `b17e1b2`.

## Why it exists

The check pays for a real failure (a clone without its delta being reused as complete). It was designed for one
builder per physical schema.

## Consequence

Reproduced on the BigQuery emulator (commit 241b0fc) with real dbt-bigquery, 2026-12-28. `pr_a` built the new
incremental `inc` and was still running a later model; a marker row was added to its table; then `pr_b` built the
same fingerprint:

- `pr_b` logged `inc__e9ed6f35c326 exists but was never registered (a previous run failed after seeding); re-seeding it.`
- The table went from ids `1, 99` to `1` while `pr_a` was still running.
- Both builds exited 0.

So one build silently replaces what the other wrote. When both write the same rows the damage is wasted work, but
models of `pr_a` that read the table between the drop and the rebuild can fail or read a partial table (read from
the code, not observed). The same happens on DuckDB with the registry rows removed by hand.

Table models have no such check: the second build runs its own `CREATE OR REPLACE` of the same name. That is
duplicated work on identical SQL; whether readers of the first environment ever see a difference is not measured.

No test covers two builds of one physical table. `tests/registry_concurrency.py` covers pointer upserts, the
lock race and simultaneous promotes only.

## Fix

Options, not decided: a per-table lease (key = physical identifier) taken before seeding and refreshed or
released in on-run-end; or register a `building` row before the first write, with owner and expiry, and treat a
table as a leftover only when that row has expired. Needs a BigQuery emulator test with two overlapping builds.

## Workaround meanwhile

Give every PR its own `physical_schema` (the dataset the PR already owns), so no two builds share a table. This
gives up REUSE between PRs. With a shared `physical_schema`, serialize the builds with one CI concurrency group.
