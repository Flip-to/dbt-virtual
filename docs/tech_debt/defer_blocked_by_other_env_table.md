---
status: paid
paid_by: Flip-to/dbt-virtual#47
area: routing
impact: medium
effort: m
bean: dbt-virtual-0041
---

# `--defer` breaks when another environment already built the unselected parent

## What

`--defer` replaces a `ref()` only when the parent's relation does not exist in the warehouse. A virtual parent's
relation is the shared physical table `<model>__<fp>`, so as soon as any environment has built it, dbt stops
deferring. `virtual_ref` then routes the ref to this environment's view, which nobody created.

## Resolution (2026-12-28)

Under `--defer`, a parent that is not selected is read (`deferred_parent_relation`,
`macros/routing/virtual_routing.sql`):

1. through this environment's view, when it points at the table dbt resolved;
2. else from that shared physical table, when a finished full build registered it;
3. else from the relation the `--state` manifest names, or the model stops with an error when there is none.

The table dbt resolves is the version this project compiles to when some environment built it, and otherwise the one
the state names, which can be older. Both orders are tested with real dbt on DuckDB
(`tests/test_dbt_duckdb_defer.py`) and on the BigQuery emulator
(`test_defer_with_state_selectors_and_a_parent_another_environment_built`). Limit: a *view* built this way points at
a table no pointer of this environment protects, so `gc` can drop it once no other environment uses it. The rest of this file describes the code at `b17e1b2`.

## Why it exists

`env_view` routing assumes the parent is either built or synced (REUSE) in the same environment. The combination
with `--defer` was never tested: the only `--defer` test mocks dbt.

## Consequence

Probe, dbt-duckdb, 2026-12-28 (`down` reads `up`; both exist in a plain prod whose manifest is the `--state`):

- `build --env pr_b --select down --defer --state ...`, nobody has built `up`: exit 0, reads prod.
- `build --env pr_a --select up`, then `build --env pr_c --select down --defer --state ...`: exit 1,
  `Table with name "analytics_pr_c.up" does not exist because schema "analytics_pr_c" does not exist`.
- The same with `--state-file` from `dbt-virtual status`: exit 0, because `up` becomes a REUSE and gets a view.

So a PR's CI result depends on what other PRs built before. The first case also passes on the BigQuery emulator;
the failing one was not run there. It needs a `physical_schema` shared by several environments.

## Fix

In `virtual_ref`, when the parent is not selected and this environment has no pointer to it, read the physical
table directly (same fingerprint, same data) or the deferred relation. Test both orders on the BigQuery emulator.

## Workaround meanwhile

Always pass a fresh `--state-file` to `dbt-virtual build`, or give each PR its own `physical_schema`. The
passthrough (`dbt-virtual dbt build`) has no `--state-file`, so it needs the second one.
