---
status: accepted
kind: developer
who: "Developer: Yuri Olive"
ticket: None
spec: None
prs: [51]
---

# A PR environment may reuse a partial table built with exactly the same window

## Context

A build over a date window (`partial_build_vars`) marks every table `partial`, and `plan` / `build` never reused a
partial table. A CI job that always passes a window therefore rebuilt everything, also on the second push of the
same PR (`docs/tech_debt/window_vars_change_fingerprints.md`).

## Decision

This amends item 2 of `docs/decisions/20261104_promotion_guards.md`, which never reused a partial table.

- In a PR environment, `plan`, `build` and `run` hash the window into the fingerprint of every table and incremental
  model, so the window is part of the physical table's name (`renamed`, `src/dbt_virtual/fingerprint.py`).
  The window is the values of the `partial_build_vars` given in `--vars`, plus `--start` / `--end` of `build` and
  `run` when there is such a value. `plan` has no `--start`: give it `_dbt_virtual_start` in `--vars`.
- `plan` and `build` reuse a partial table only when its name holds the window of this build.
- The base environment and the environments listed in `env_schemas` keep the plain names. So do `--empty`,
  `_dbt_virtual_partial: true`, and a window var set in `dbt_project.yml` but not in `--vars`. A partial table with
  a plain name is never reused.
- A name is shared only when everything above the model is built in the same run or is up to date. Otherwise the
  environment is part of the name too, for tables, views and routines, and nobody else reuses it. That is the case when
  `--select` / `--exclude` leave out a parent that is not up to date, when a view or routine above the table changed
  and `run` (which builds neither) is used, and when a dbt model or snapshot above it is not virtual: `build` does
  not build it, so nothing says which window it holds. Make such a model virtual to share the tables below it;
  a snapshot cannot be virtual, so tables below one are never shared.
  A seed does not count, because no window changes it: load a changed seed before the build.
- A view or routine over such tables changes its fingerprint too, so it is deployed again when they are renamed.
- A model whose table is already built in full keeps the plain name and is reused, as before.
- Nothing else about a partial table changes: it is not promoted, not cloned as an incremental seed, and not read by
  a deferred `ref()`.
- The pointer of a reused table takes the `build_quality` the table was built with, in the statement that writes the
  pointer, and `partial` when the table is no longer registered. A rollback writes `partial` when the release row or
  the table's latest registration says so (since 2026-12-29 the latest registration alone decides:
  `docs/decisions/20261229_dates_in_vars_make_new_objects_partial.md`).

## Why

With the same code and the same window, the build would produce the table that already exists, so the reuse saves
the scan. The difference is source data that arrived after the first build, as for any reused table.

The plain fingerprint is not enough: `--empty` renders the same SQL as a full build, and a var can change the data
without appearing in the SQL. With the window in the name, only builds over that window write the table, so there is
nothing to withdraw when another build, an interrupted one or an older version of the package writes the same model.

## Alternatives

- Record the window in the registry and compare it. This was built first in the same PR and dropped in review: a
  recorded window stays behind when another build overwrites the table and stops before it registers it, when two
  builds overlap, under `dbt retry`, and with an older version of the package.
- Require the same window only for the models it affects. More reuse, also between PRs with different dates, but a
  var can change the data without appearing in the compiled SQL. Left open in the tech debt above.

## Impact

- Reuse needs a window that stays the same: set it from the PR's creation date, not from today.
- `dbt-virtual run` with a window refuses an environment whose tables were built without it, unless `--allow-changes`.
- `promote` refuses such a release for two reasons: its fingerprints match no code, and its rows are `partial`.
- `plan --print-fps` and `dbt-virtual dbt` use plain fingerprints: tables built with them over a window are not
  reused. `dbt-virtual dbt --env <env> ... --defer` still finds the tables that `build` made for the same window.
- `build --full-refresh` does not copy the base environment's history into an incremental model. Its table has the
  same name as one with that history, so another PR environment can reuse the table without it.
- A view built alone with `--defer` that is also below a model that is not virtual keeps the relation it was deferred
  to on the next full build, as before. The tables below it are not shared, so only that environment sees it.
- A table built from a windowed parent stays in use after a full build of that parent appears.
- An `--empty` or otherwise partial run without a window still writes to plain names, as before
  (`docs/tech_debt/partial_run_can_overwrite_a_full_table.md`).

## Who

Developer: Yuri Olive chose the reuse for the same window (chat, 2026-12-28); design by Agent: Claude (session
063ef052-160e-4993-bb03-b089ee12c219).
