---
status: accepted
kind: developer
who: "Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by Yuri Olive (the spec; the PR's own additions are pending its review)"
ticket: None
spec: docs/specs/20261229_interval_tracking.md
prs: [55, 64]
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
`partial`, with or without dates: an append does not load what an earlier window left out. So a run without a window
stops at such a table before it changes anything, and asks for `--full-refresh`. A registered table that is gone gets
the quality of the run that creates it again. A run over dates marks its registry rows `partial` before it creates the
table, also when it clones the base table first, so a failed model, a partly successful microbatch model and a
`dbt retry` all find `partial`. A run without a window that fails to complete a `partial` table drops it again (with
`build_lease_minutes: 0` it stays, `partial`).

One point adds to the spec's text: only `_environments` pointers prove that a table already existed. A release row
does not: `gc` can drop its table, and a later windowed build would create it again.

`--start` / `--end` of `dbt-virtual build` and `run` count as a window too, whatever their value (a relative one such as
`1 week ago` as well). They arrive as `_dbt_virtual_*` vars, which PR 55 exempted, as the spec said, and left as a
question. The owner answered it on 2026-12-29: count them. A model that reads them holds a window, its fingerprint does
not change with it, and nothing else kept it out of production. For the same reason every view and routine such a run
deploys is `partial`, also when an environment holds the same fingerprint as complete: that one may read other days.
Their DDL, stored in `_releases` under that fingerprint, is never used for a complete release or a new environment. And
`promote` also refuses a complete release when a later run rebuilt one of its tables over a window, and deploys again a
view or routine that the target holds as `partial`. A release built again without the window loses its partial rows. When
only a partial build recorded the DDL of a complete view or routine, the release is not sealed (`init-env` warns).
A rollback records the table's latest registered quality; the release row counts only when that
table has no registration with a quality (written by `adopt`, or before the column existed).
A view or routine is taken from the release's complete row when it has one.
A run that rebuilds a table over a window marks every registration of that table, so the mark outlives the pointer of the
environment that ran it (two more statements, only when such a table was rebuilt). For a table, `promote`
goes by the latest registration: a later complete rebuild clears the mark.
This replaces "when the release row or the table's latest registration says so" of
`docs/decisions/20261228_reuse_partial_tables_of_the_same_window.md`.

## Why

The package cannot know which vars are windows, and a wrong `full` reaches production while a wrong `partial` only
costs a rebuild or one line of config.

## Alternatives

- Require `partial_build_vars` to be set. It is what failed: nothing tells a project that it forgot.
- Keep `--start` / `--end` exempt. SQLMesh allows them only outside production, or to restate days
  (`docs/concepts/plans.md` in its repository), and the Rust client of dbt State puts a microbatch model's window in its
  reuse key (`run_cache_request.rs` in `dbt-labs/dbt` at `b0c5896`), both read 2026-12-29.
- Look for the date in the compiled SQL. A date read by a model that is not virtual is not in any virtual SQL.

## Impact

- On upgrade, a project that passes dates to every run gets `partial` rows. Such tables are not promoted, cloned or
  reused outside a PR environment that names the window. A project whose PR environments are listed in `env_schemas`
  loses reuse there: set `partial_build_vars` and unlist them.
- `build --start` / `--end` that loads the whole history of a new table is marked `partial` too: nothing tells that the
  range is complete. Build a new table without them.
- A var that holds a date and is not a window has to be listed in `complete_build_vars`.
- A run without a window that would add to a `partial` incremental table stops and drops nothing;
  `--full-refresh` rebuilds it. The implementing session recorded that the owner chose this on 2026-12-29 ("Ask before dropping"), over the spec's first
  text (replace the table by itself), because the drop left the views over it failing until the rebuild ended.
  Such a run deploys `partial` views and routines again. `full_refresh: false`, companion state and a bare
  `dbt run` without the `on_run_start` hook keep appending: the table stays `partial`.
- A model that reads no date var keeps its fingerprint, so a windowed build can share its table with production;
  production's next run without a window then stops until `--full-refresh`. Who may write into a shared table is
  PR 6 of the spec.
- Extra registry reads, per location (per model with `registry_write_mode: per_model`, and always per virtual view):
  one when the run builds an incremental model, one when it has a date window (with `--start` / `--end`, only when it
  adds to an incremental table), and one when an incremental table was `partial` or, with a window,
  registered at all. A run that `partial_build_vars` or `--empty` marks reads nothing. Completing a release reads once.
  `promote` reads each table's latest quality once per location (twice with several locations, or across
  projects: source and target).
  The quality is written in the rows' own statements, with no `UPDATE` after them; a rebuilt partial
  table costs two `UPDATE`s before them, for its earlier rows: per location and 200 objects, or per model with
  `registry_write_mode: per_model`. `promote` writes the quality with the pointer, one `UPDATE` less per location.
- Still not seen: windows given as numbers, environment variables or `dbt_project.yml` vars.
- A table recorded as complete, overwritten over a window by a build that stops before it registers, stays recorded
  as complete (`docs/tech_debt/partial_run_can_overwrite_a_full_table.md`).
- Three cases stay `partial` although the table is complete, so a promotion is refused and nothing wrong is promoted.
  A full rebuild registers only the environment that ran it: the rows of older releases (`promote` reads the
  table's latest registration instead), and the pointers of other environments, stay `partial` until they are built again. And a `dbt retry` that completes a
  microbatch model of a run without a window registers `partial`; `--full-refresh` makes it `full`. Last, a
  `full_refresh: false` model whose `partial` table is gone, built with `--full-refresh`: drop the table and build
  without that flag.

## Who

The spec proposes it (session 063ef052-160e-4993-bb03-b089ee12c219); implemented by session
01JdL4wNRVUN2WxXaioqombc, which chose that only pointers prove a table existed and recorded the owner's choice to stop
instead of rebuilding. The review of the PR (session 063ef052-160e-4993-bb03-b089ee12c219) added the rule for tables
that are gone. The owner asked for the PRs to be reviewed and merged on 2026-12-29; no second person read this one.

PR 64 (session 063ef052-160e-4993-bb03-b089ee12c219): the owner chose to count `--start` / `--end`. That every view and
routine is then `partial` came from the review of that PR; the owner has not reviewed it.
