---
status: paid
paid_by: Flip-to/dbt-virtual#51
area: lifecycle
impact: low
effort: s
---

# REUSE pointers can carry the quality of the invocation, not of the reused release

## What

`TECH_DEBT(reuse_pointer_build_quality)` in `macros/lifecycle/guards.sql`. `build_quality()` (since replaced by
`object_build_quality`) was computed per dbt invocation (`flags.EMPTY`, `partial_build_vars`, `_dbt_virtual_partial`). A pilot
reported that in a `--empty` run the REUSE tables (zero-compute pointers to an existing full build)
were also recorded as `build_quality = 'partial'`, so promote refuses them.

## Resolution (2026-12-28)

`virtual_sync_reused_views` gives the pointer the `build_quality` of the table's latest
registration, and resets a pointer that was `partial` when it moves to a full table
(`tests/test_dbt_duckdb_same_window.py`). The rest of this file describes the code before that.

## Why it exists

The quality stamp does not know whether the table was built in this invocation. Not reproduced in
this repo: the pilot report is the only evidence (2026-11-05); the code path that stamps REUSE
pointers was not traced.

## Consequence

A REUSE pointer from a `--empty` run cannot be promoted although its table is a full build.

## Status 2026-12-28: reported symptom not seen at 0.2.3

Probe with dbt-duckdb at `b17e1b2`: `pr_1` built `up` and `other` in full; `pr_2` then ran `build --release r2
--state-file ...` with `DBT_EMPTY=true` and a changed `other`. The release rows were right (`up` = full, `other` =
partial). The `pr_2` pointer of the reused `up` had `build_quality` NULL, not `partial`: the REUSE sync
(`virtual_sync_reused_views`) does not write the column at all. Open question, not tested: a pointer that was
`partial` and then becomes a REUSE of a full table may keep the old value, since the upsert does not reset it
(`macros/adapters/dispatch.sql:619-642`). Promotion was not run in this probe.

## Fix

A REUSE pointer keeps the `build_quality` of the release row of the reused table. Needs a test
with a `--empty` build next to a REUSE table.

## Workaround meanwhile

Run the build that is meant to be promoted without `--empty`.
