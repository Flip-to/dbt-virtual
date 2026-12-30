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
  source before and after the clone. Only days under the same `recorded_at` in both reads count.
- The lease pre-hook compares the window the model sees with the one on-run-start saw, and stops the model when they
  differ: dbt hides vars under a project's name from the hooks of a package (`VarProvider.vars_for`, dbt-core 1.12).
- Rows that stay are never deleted and inserted again, because on BigQuery those are two jobs.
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
plain `dbt retry` of such a project stops. Where the warehouse has no modification time (DuckDB, PostgreSQL), the
history inherited from an untracked table ends at the base environment's last registration of it.

Differences from the spec's section 2: the column for when a range was built is the existing `recorded_at`, not
`built_at`, and `promote` into another project does not copy the rows yet (spec PR 5, which is the first to read them).

Statements added per run and registry, whatever the number of models: at the start one read, one `DELETE` and one
`INSERT`; at the end the same, and on BigQuery and Snowflake one read of the tables' creation times. A model with virtual
parents adds a read of the environment's pointers at the end, and at the start when an `interval` parent is not in the
run. A run that clones adds up to six (`tests/test_interval_days.py`,
`test_recording_takes_the_same_statements_for_any_number_of_models`).

## Who

Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), 2026-12-29.
