---
status: accepted
kind: developer
who: "Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by Yuri Olive (the spec; the PR's own choices are pending its review)"
ticket: None
spec: docs/specs/20261229_interval_tracking.md
---

# Days of an `interval` table are removed before a run and added after it

## Context

PR 4 of `docs/specs/20261229_interval_tracking.md` records which days each tracked `interval` table holds. A build
can stop between writing a table and registering it, and hooks run in several separate steps.

## Decision

- on-run-start removes the days the run is about to write and adds a `pending` row; on-run-end turns it into
  `built` rows, only for a model that succeeded and only for days whose parents were complete.
- The `end` var is exclusive.
- A clone takes the days of its source as `inherited`.
- A day that the window covers only in part is removed and not added. A run cut by anything but the window (`--sample`,
  `--start` / `--end`, a second date var) removes days and adds none.
- What the run did not build itself is read twice, a parent of another run at the start and at the end, a clone's
  source before and after the clone. Only days under the same `recorded_at` in both reads count, and a parent without days
  counts only when it was complete in both. The first read of the parents comes after the views of reused models are written.
- A parent counts only when the environment points at the version this project compiles to. `ref()` can read either that
  one or the environment's (`--defer`, `ref_resolution`), so in any other case nothing is recorded.
- A clone of a table that was never tracked inherits the days between its first and last day with rows, by the
  same rule as a run with no window (below), read from the clone. When the table was last written is only an upper bound, on BigQuery and Snowflake, because
  promotions, clones and descriptions move that time too. Rows after the day of the run are not looked at.
- A `table` or `view` parent whose code, or that of an ephemeral model in it, reads an interval var can hold only a window, and does not count.
- A run with no window records only the days between the first and the last one its table has rows for, without those
  two, which can hold a part of the day; a first day that is the declared `start` counts. A model can cut its
  rows by itself, with a default of its own, an `if` block or a macro, and the hook sees none of that. A pattern search
  over the model's code was tried first and missed forms in two review rounds.
- The lease pre-hook compares the window the model sees with the one on-run-start saw, and stops the model when they
  differ: dbt hides vars under a project's name from the hooks of a package (`VarProvider.vars_for`, dbt-core 1.12).
- Rows that stay are never deleted and inserted again, because on BigQuery those are two jobs.
- A table that was replaced is recognized by its creation time. The BigQuery emulator test checks that a
  `--full-refresh` changes it; not verified on real BigQuery or Snowflake.
- Rows share `_intervals` with the older `--start` / `--end` notes and are told apart by the new `origin` column.

## Why

A run that stops leaves days missing, never days too many. An exclusive `end` records one day less when a project
means it as inclusive, which is the safe error. SQLMesh treats a date given as `end` as inclusive
(`sqlmesh/core/snapshot/definition.py`, `inclusive_exclusive`, commit `628e3b21bc`), so this is a choice to confirm.

## Alternatives

- Record the window after the run only: a killed run would leave days recorded that the table no longer holds.
- A new table for the days: one more registry object in three dialects, for the same rows.

## Impact

`_intervals` gains `origin`, `table_created_at` and `run_id`; older registries are migrated by `ADD COLUMN`. A
project that sets `interval_vars` must give them defaults, or a run on a tracked table without them is refused. A
plain `dbt retry` of such a project stops.

Differences from the spec's section 2: an untracked source gives its clone the days between its first and last day with rows, not the days up to
its last write, and `recorded_at` is then the end of the range; a parent in another version, and a parent rebuilt from a
window, record nothing; a run with no window records the days between the first and last day with rows. Also, the column for when a range was built is the existing `recorded_at`, not
`built_at`, and `promote` into another project does not copy the rows yet (spec PR 5, which is the first to read them).

Statements added per run and registry, whatever the number of models: at the start one look at the columns of `_intervals`, one read, one `DELETE` and one
`INSERT` per 2000 rows; at the end one read, one `DELETE`
and one `INSERT` per 2000 rows, and on BigQuery and Snowflake one read of the tables' creation times. A run with no
window reads the days with rows once more at the end. A model with virtual
parents adds a read of the environment's pointers and one of the parents' days at the end, and both at the start when a
parent is not in the run (twice when the project calls `on_run_start()` itself and `dbt-virtual build` runs it). A run
that clones adds up to six and one more look at the columns, a clone of an untracked table one more, which reads the partition metadata on BigQuery and `interval.column` of the clones elsewhere, and one
that drops an unfinished table one (`tests/test_interval_days.py` counts the start and the
end for several models; the numbers for clones, outside parents and dropped tables are read from the code).

## Who

Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), 2026-12-29.
