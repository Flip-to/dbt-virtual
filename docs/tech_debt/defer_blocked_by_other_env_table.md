---
status: open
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

The code marker `TECH_DEBT(defer_blocked_by_other_env_table)` is not in place yet: the review that wrote this file
was not allowed to change package code (2026-12-28). Add it at `virtual_ref` in
`macros/routing/virtual_routing.sql` with the fix.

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
