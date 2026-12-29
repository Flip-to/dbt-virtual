---
status: open
area: lifecycle
impact: low
effort: m
bean: dbt-virtual-0041
---

# `promote` does not check that the target has the parents a release was deferred on

## What

A view or routine built with `--defer` is stored so that it reads the target environment's own view of its parent
(`undefer_parent_sql` in `macros/adapters/dispatch.sql`). `virtual_snapshot_release` leaves the parent out of the
release, because the source environment has no pointer to it, and the pre-flight of `virtual_promote` checks only the
physical tables of the release.

## Why it exists

The pre-flight was written for releases that hold everything their objects read.

## Consequence

By reading, not reproduced (2026-12-28): when the target does not have the parent, or has a version without a column
the view uses, `CREATE VIEW` fails after the table views of the release were already repointed. The promote stops with
the warehouse's error; nothing reads wrong data silently.

## Fix

In the pre-flight of `virtual_promote` and `virtual_rollback`, for each view or routine of the release, refuse when a
virtual parent is neither in the release nor present in the target environment, and name the parent to build.

## Workaround meanwhile

Build a release that will be promoted without `--defer`, or select the parents too (`--select +my_view`).
