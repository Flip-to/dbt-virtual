---
status: draft
ticket: None
bean: dbt-virtual-0049
prs: []
---

# Interval tracking: know which days a table holds, and fill only the missing ones on promotion

The goal is a replacement for SQLMesh, reached in small steps. This is the largest piece still missing.

## Problem

dbt-virtual knows whether a table is `full` or `partial`, not which days it holds. Four consequences:

1. **A windowed table can reach production.** `build_quality` is `partial` only for `--empty`, a var listed in
   `partial_build_vars`, or `_dbt_virtual_partial` (`build_partial_reasons`, `macros/lifecycle/guards.sql`). A build with
   dates in `--vars` and no `partial_build_vars` is registered as `full`. Probe on real dbt-duckdb, 2026-12-29, at
   `0e65348`: source of 10 days, build over 3 days.

   | Where the dates are read | How it was promoted | Result |
   |---|---|---|
   | in the model itself | `dbt-virtual promote` | refused: the fingerprint differs from the production code |
   | in the model itself | `virtual_promote` without `expected_fps_json` | promoted, production shows 3 of 10 days |
   | in a non-virtual view above it | `dbt-virtual promote --no-audit` | promoted, production shows 3 of 10 days |

   The last case passes because an ancestor that dbt-virtual does not build is hashed by its raw SQL and macros
   (`compute_manifest_fingerprints`), so its dates never reach the fingerprint. Not tested: whether the BigQuery
   partition audit, on by default for the base environment, stops it.
2. **Promoting a change to an incremental model means building all of it, or keeping old history.** A table built over
   a window is thrown away: production builds it again from the start.
3. **The dates are part of the fingerprint.** The same code over other dates is another table, so two windows never add
   up to one table.
4. **`_intervals` is written and never read.** `sync_env_view` and `write_location_registry_rows` insert `--start` /
   `--end` as given. Nothing removes a row when the table is overwritten.

## Decision

Choices marked **[open]** need the owner's answer before their PR starts. When the spec is accepted, the choices that
outlive it get their `docs/decisions/` files, in the PR that implements each one.

### 1. Three ways to complete a table

Each virtual model has one fill kind, shown by `plan`:

| Fill kind | Which models | What a windowed build is worth | How promotion completes it |
|---|---|---|---|
| `interval` | incremental models that declare it (below) | its days count | builds only the missing days |
| `rebuild` | `table` models | a preview | builds the table once, without a window |
| `preview_only` | every other incremental model | a preview, never promoted | needs a build of the whole model |

A model is `interval` only when its config says so. It is never guessed:

```yaml
meta:
  dbt_virtual:
    interval: {column: event_date, start: "2024-01-01", lookback: 3}
```

By declaring it, the author states that:

- the model replaces whole days of `column` (`insert_overwrite` by partition, or delete and insert by date);
- the start and end it is given are the only thing that decides which days it writes;
- it does not read or edit its own table (`{{ this }}` in the query, or a hook that deletes from it), so the order in
  which days are built does not change them.

dbt-virtual checks what it can and refuses the declaration otherwise: the strategy, a partition column equal to
`column`, and no `this` in the raw SQL or the hooks. `this` passed to a macro only to find the newest date is a
false alarm of that check, and must be moved behind the window vars first.

Merge by key stays `preview_only`: a row that moved or disappeared in the source is not removed by building another
day, and the result can depend on the order of the builds. SQLMesh draws the same line: its documentation calls
`INCREMENTAL_BY_UNIQUE_KEY` and self-referential models non-idempotent, and with a limited start date it builds them
as a preview that production cannot reuse
([model kinds](https://sqlmesh.readthedocs.io/en/stable/concepts/models/model_kinds/),
[plans](https://sqlmesh.readthedocs.io/en/stable/concepts/plans/), read 2026-12-29).

A model with companion state (`docs/decisions/20261105_companion_state_for_manifest_tracked_models.md`) decides its own
window from that state, so it cannot be `interval` either.

**[open] A. History copied from production.** Today an incremental model with a new fingerprint starts as a clone of
the production table (`SEED_INCREMENTAL`): old history made by the old code, new days by the new code, promoted as
`full`. The proposal keeps this, records those days as `inherited`, and makes `promote` list them. The stricter choice
is to rebuild them.

### 2. Which days a table holds

`_intervals` becomes the record of days per physical table, one row per continuous range `[start, end)` in UTC days:
the columns it has, plus `origin` (`built` or `inherited`) and `table_created_at`.

PR 51 first recorded the window in the registry and dropped it, because the record outlived the data
(`docs/decisions/20261228_reuse_partial_tables_of_the_same_window.md`, Alternatives). Each case has an answer here:

| How a record went stale in PR 51 | Answer |
|---|---|
| A build overwrites the table and stops before it registers | The days a build will write are removed **before** it writes, and added after it succeeds. A crash leaves days missing, never days too many |
| Two builds overlap | Removal, build and insert happen under the table's build lease (`DECISION(build_leases_per_physical_table)`) |
| `dbt retry` | The removal is in the pre-hook, which runs again in the retry |
| An older package version replaces the table | `table_created_at` no longer matches the warehouse, so the rows are ignored. An older version that writes into the table without replacing it is not caught: upgrade every writer first |
| An incremental appended to an empty or windowed table gets the window | Days are added only to a table of kind `interval`, and only the days this build wrote |

A build without a window records `[start, today)` for an `interval` model. A table registered as `full` before this
feature counts as `[start, the day it was registered)`.

`lookback: N` means data can arrive N days late: a day counts only when it was built at least N days after it. Late
days are then built again by the next fill instead of staying incomplete.

A day also counts only when what the model read was complete for it: every `interval` ancestor holds that day, extended
by the model's `lookback`, and every other virtual table above it is complete. Below a model that dbt-virtual does not
build, nothing says what was read, so the days count only for the environment that built them, as in PR 51.

### 3. The dates leave the fingerprint

A new setting names the vars that carry the window:

```yaml
vars:
  dbt_virtual:
    interval_vars: {start: backfill_start, end: backfill_end}
```

The compile that computes fingerprints then gives those vars two fixed dates, in every environment, and the build
gives them the real ones. One table per code, whatever the window. `build` already compiles separately from building,
so this adds no dbt invocation.

This also removes the check that stops a windowed table today (row 1 of the table in Problem), so it must not ship
before `promote` checks days. The setting is opt-in: turning it on renames once every table whose SQL holds the
window, and those tables are built again unless they are adopted.

### 4. Building in a PR environment

- An `interval` model has one table per fingerprint, shared by every environment. `build` fills only the days of its
  window that are missing. PRs with different windows add days to the same table.
- `rebuild` and `preview_only` models keep the window in the table's name, as PR 51 made it. That decision is narrowed,
  not reverted.
- A shared `interval` table can hold more days than the PR asked for. A test that counts rows without a date filter
  can therefore see days of another PR.

### 5. Promotion

`promote` works out, for each table of the release, the days from `start` to today that are missing:

1. **Nothing missing**: it moves the views. No table is built (SQLMesh calls this a virtual update).
2. **Days missing**: it changes nothing, lists the model and its missing ranges, and exits with an error.
3. **`promote --fill`**: it first builds the missing days of `interval` models and the incomplete `rebuild` tables, in
   dependency order and in the physical schema only, checks again, and then moves the views. Production shows the old
   version until everything is complete. `--max-fill-days` stops a fill that is larger than expected.
4. **An incomplete `preview_only` table**: always refused, also with `--fill`. The message names the command that builds
   the whole model.

`virtual_promote` makes the same check when it is run without the CLI. Rollback only moves views and lists tables with
missing days.

**[open] B. Refuse by default, or fill by default?** The proposal is to refuse, because a fill spends warehouse money
that the person who typed `promote` may not expect.

### 6. Closing today's gap first

Before any of this, a build whose `--vars` hold a value that looks like a date is registered as `partial`, unless the
var is listed in a new `complete_build_vars`. It is a rule about the value because the package cannot know which vars
are windows. A window given as a number (`days: 3`) is not caught and still needs `partial_build_vars`.

This makes such tables not reusable outside a PR environment that names the window. A project that lists its PR
environments in `env_schemas` and passes dates would lose all reuse. The release notes must say so, and such a project
sets `partial_build_vars` and unlists the environment when it upgrades.

## Which models this helps

Static count on the largest downstream project, 2026-12-29: raw SQL, macros and config of the 127 virtual tables in its
dbt manifest. Nothing was run, and no model was tested for giving the same result when days are built out of order.

| Fill kind | Models | Why |
|---|---|---|
| `interval` as they are | 13 | replace partitions, take an explicit start and end, do not read themselves |
| `interval` after a change to the model | 15 | replace partitions, but take the window from the clock (6) or from their own newest date (7), or also write days outside the window (2) |
| `preview_only` | 44 | merge by key (38), or read or edit their own table (6) |
| `rebuild` | 55 | `table` models; 9 of them hold only the current run's window by design |

So 44 of the 72 incremental models (61%) are preview-only. 10 of the 38 merge models have a date in the key: they are
the first candidates to become `interval`, if their strategy changes to replacing days.

All 13 models have a preview-only model above them, and all 13 have a non-virtual model above them. For that project:

- changing only an `interval` model gets the full benefit: production fills its missing days;
- changing a model above it still costs a whole build of the preview-only one;
- days are shared between PRs only once the models in between are virtual, and only while the preview-only models above
  are complete tables (unchanged by the PR, so reused from production).

### Sharing between PRs with different dates

The earlier recommendation was not to build it: 109 of those 127 tables depend on the window, so only 18 could be
shared by leaving the others alone (static count, 2026-12-29). That judged CI savings only, and assumed that a table the
window affects can never be shared. With days recorded, it can, if it is `interval`.

The conclusion for CI alone does not change much: 13 tables at most today, and only under the two conditions in the
last point above. The reason to build this is promotion. Sharing between dates comes with it, and is not a separate
step.

## Alternatives

- **Keep one table per window and copy the days on promotion.** No shared table, but it copies data, needs a rule for
  overlapping windows, and still needs to know which days are complete.
- **Read the days from the warehouse's partition metadata.** No record to go stale, but a partition that exists is not a
  partition that is complete, and a day without rows looks missing. It stays as a second check (the coverage audit).
- **Guess the fill kind from `insert_overwrite`.** 21 of the 34 models with that strategy in the count above would be
  wrong today.
- **Hash the raw SQL and macros instead of compiling with fixed dates.** Already done for ancestors that are not
  virtual, and it ignores the clock as well. But any edit to a macro, even a comment, would rebuild everything below it.
- **Use dbt's `microbatch` strategy as the declaration.** It has an event time, a begin and a lookback, and could map to
  `interval` later. Requiring it would mean rewriting every model first.

## Rollout

Stacked PRs, each with its tests, its decision file, and no change for projects that do not turn it on, except PR 1.

| PR | Content | Depends on |
|---|---|---|
| 1 | Dates in `--vars` make a build `partial`; `virtual_promote` refuses it (section 6) | none |
| 2 | `interval` config, its checks, and the fill kind in `plan`. No change in behavior | none |
| 3 | `_intervals` records days: removal before the write, insert after it, `status` shows the ranges. Nothing reads them to decide | 2 |
| 4 | `promote` refuses missing days and lists them; moves only the views when there are none | 3 |
| 5 | `interval_vars`: the dates leave the fingerprint | 4 |
| 6 | `build` fills only the missing days; one table per `interval` model | 5 |
| 7 | `promote --fill` | 4, 6 |

PR 1 is worth merging alone: it closes the gap that exists today. PRs 1 to 4 do not change any table name.

Not in this plan: rebuilding days on request (SQLMesh calls it restatement), intervals shorter than a day, running
models on their own schedules, and changing any downstream project.

To settle while building:

- Does `CREATE OR REPLACE TABLE` change `creation_time` on BigQuery, Snowflake and the emulators? PR 3 relies on it.
- `is_incremental()` makes a model compile differently once its table exists (`docs/guides/how_it_works.md`, open
  there). Do two fixed dates give the same SQL before and after the first build? PR 5 needs a test for it.
- How many registry statements do PR 3's removals add on BigQuery? They must stay one per location, not one per model
  (`docs/decisions/20261104_batched_registry_writes.md`).

## Verification

Each on real dbt-duckdb and on the BigQuery emulator, failing before its PR:

| PR | Test | Expected |
|---|---|---|
| 1 | The two promotions of 3 of 10 days in Problem | both refused, production unchanged |
| 2 | Declare `interval` on a merge model and on one that reads itself | both refused, with the reason |
| 3 | Kill a build between the write and the registration; retry; run two overlapping builds | no day recorded that the table lacks |
| 4 | Promote with 3 of 10 days, then with 10 | refused with the 7 missing days listed; then no table is built |
| 5 | Plan the same code with two windows | the same fingerprint; another one when the SQL changes |
| 6 | Two PR environments with overlapping windows | the second builds only the days the first did not |
| 7 | Promote 3 of 10 days with `--fill` | 7 days built; the result equals a build of all 10; production never shows a partial table |

For PR 7, also on one real downstream `interval` model in a sandbox: compare the filled table with a full build, with
`dbt-virtual diff`.
