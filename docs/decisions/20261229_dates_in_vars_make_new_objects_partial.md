---
status: accepted
kind: developer
who: "Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by Yuri Olive (the spec; the PR's own additions are pending its review)"
ticket: None
spec: docs/specs/20261229_interval_tracking.md
prs: []
---

# A build with a date in `--vars` registers what it creates as partial

## Context

`build_quality` was `partial` only for `--empty`, `partial_build_vars` and `_dbt_virtual_partial`. A project that
passed its window as ordinary vars could promote a table holding a few days (spec, Problem 1; reproduced on real
dbt-duckdb: `tests/test_dbt_duckdb_date_vars.py`).

## Decision

Section 6 of `docs/specs/20261229_interval_tracking.md`. A var in `--vars` whose value looks like a date makes every
object the build creates `partial`, unless the var is listed in `complete_build_vars`. "Creates": every `table`
model; an incremental table unless an environment already points at it as complete and it is not full-refreshed; a
view or routine unless an environment already holds its fingerprint as complete. Virtual views and routines now get a
`build_quality`.

An incremental model that is not full-refreshed also stays `partial` when its table's latest registration is
`partial`, with or without dates: an append does not load what an earlier window left out.

One point adds to the spec's text: only `_environments` pointers prove that a table already existed. A release row
does not: `gc` can drop its table, and a later windowed build would create it again.

`dbt-virtual build --start` / `--end` arrive as `_dbt_virtual_*` vars and are exempt, as the spec says. Is that right?
A model that reads them holds a window, and its fingerprint does not change with it. Open for the owner.

## Why

The package cannot know which vars are windows, and a wrong `full` reaches production while a wrong `partial` only
costs a rebuild or one line of config.

## Alternatives

- Require `partial_build_vars` to be set. It is what failed: nothing tells a project that it forgot.
- Look for the date in the compiled SQL. A date read by a model that is not virtual is not in any virtual SQL.

## Impact

- On upgrade, a project that passes dates to every run gets `partial` rows. Such tables are not promoted, cloned or
  reused outside a PR environment that names the window. A project whose PR environments are listed in `env_schemas`
  loses reuse there: set `partial_build_vars` and unlist them.
- A var that holds a date and is not a window has to be listed in `complete_build_vars`.
- A run without a window that would add to a `partial` incremental table stops and drops nothing;
  `--full-refresh` rebuilds it. The owner chose this on 2026-12-29 ("Ask before dropping"), over the spec's first
  text (replace the table by itself), because the drop left the views over it failing until the rebuild ended.
  Such a run deploys `partial` views and routines again. `full_refresh: false`, companion state and a bare
  `dbt run` without the `on_run_start` hook keep appending: the table stays `partial`.
- A model that reads no date var keeps its fingerprint, so a windowed build can share its table with production;
  production's next run without a window then stops until `--full-refresh`. Who may write into a shared table is
  PR 6 of the spec.
- A run that passes dates or builds an incremental model reads the registry once or twice more per location (per
  model with `registry_write_mode: per_model`, and per view or routine with dates).
- Still not seen: windows given as numbers, environment variables or `dbt_project.yml` vars.
- A table recorded as complete, overwritten over a window by a build that stops before it registers, stays recorded
  as complete (`docs/tech_debt/partial_run_can_overwrite_a_full_table.md`).

## Who

The spec proposes it (session 063ef052-160e-4993-bb03-b089ee12c219); implemented and the two differences chosen by
the agent (session 01JdL4wNRVUN2WxXaioqombc). The owner's approval is the PR's review.
