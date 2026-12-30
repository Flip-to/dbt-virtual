---
status: open
area: lifecycle
impact: low
effort: m
bean: dbt-virtual-0041
---

# An interrupted partial run can leave its table registered as full

## What

`TECH_DEBT(partial_run_can_overwrite_a_full_table)` in `macros/lifecycle/guards.sql`. `build_quality` is written after
dbt has built the table. When a partial run writes to a physical table that is registered as `full` and dies before it
registers it, the row still says `full`.

The same happens with two overlapping runs over one `table` model, which takes no lease: a complete build writes the
table, a run over a window rebuilds it and registers `partial`, and the complete build, which registers at its end,
writes `full` last (traced from the code in the review of Flip-to/dbt-virtual#64, 2026-12-29, not reproduced).

## Why it exists

A physical table is shared by every environment with the same code, and an `--empty` run renders the same SQL as a full
one. Date windows given in `--vars` no longer do this in PR environments with `dbt-virtual build` and `run`: the window
is part of the table's name (`docs/decisions/20261228_reuse_partial_tables_of_the_same_window.md`). `dbt-virtual dbt`
and dbt runs that use `plan --print-fps` keep the plain names, so there a window still does.

## Consequence

Another environment can reuse or promote the emptied table. Traced from the code in the review of
Flip-to/dbt-virtual#51 (2026-12-28), not reproduced. It needs a partial run that rebuilds an unchanged model,
which `build` with a state file and without `--full-refresh` does not plan.

## Fix

Give `--empty` builds of PR environments their own table names too, or refuse a partial run over a table registered as
`full`.
For overlapping runs: keep `partial` when a partial registration of the table is newer than the start of the run.

## Workaround meanwhile

Pass a state file to `--empty` builds, so tables that are already built are reused instead of rebuilt.
For a date window in a PR environment, use `dbt-virtual build`, not `dbt-virtual dbt` or `--print-fps`.
