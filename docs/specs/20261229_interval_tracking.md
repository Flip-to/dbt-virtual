---
status: draft
ticket: None
bean: dbt-virtual-0049
prs: [52]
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

`_intervals` becomes the record of days per physical table: one row per continuous range `[start, end)` in UTC days, with
when it was built (`built_at`), `origin` (`built` or `inherited`) and `table_created_at`.

PR 51 first recorded the window in the registry and dropped it, because the record outlived the data
(`docs/decisions/20261228_reuse_partial_tables_of_the_same_window.md`, Alternatives). Each case it names has an answer:

| How a record went stale in PR 51 | Answer |
|---|---|
| A build overwrites the table and stops before it registers | The days a run will write are removed in on-run-start, **before** it writes, and added in on-run-end after it succeeds. A crash leaves days missing, never days too many |
| Two builds overlap | A new lease, below |
| `dbt retry` | on-run-start runs again in the retry, so it removes the same days again |
| An older package version replaces the table | `table_created_at` no longer matches the warehouse, so the rows are ignored. An older version that writes into the table without replacing it is not caught: upgrade every writer first. DuckDB and PostgreSQL give no creation time, so there the case is not caught at all |

**The lease.** Today's build lease is not enough: it covers only the incremental tables that a run is about to create,
not a registered table and not `--full-refresh`, and two builds of one environment share it
(`docs/decisions/20261228_build_leases_per_physical_table.md`, Impact). Every write to an `interval` table needs a lease
owned by the **run**, held from the removal to the insert. The insert happens only if the run still holds it, because
it expires (120 minutes by default).

**Recorded days replace `build_quality` for `interval` models.** Otherwise a table filled with 3 days and then 7 would
stay `partial`, although all 10 are recorded. This changes every reader of `build_quality`: the promotion guard, the
planner, seeding, deferral, reused views and rollback. An `--empty` build records no days.

**Built is not the same as settled.** `lookback: N` means data can arrive N days late. A day still inside the lookback
counts as present, and the next fill builds it again. A day that has left the lookback counts only if it was built at
least N days after it. So a full build made today is complete today, and a candidate built a month ago must refresh the
days that were recent back then.

**Tables from before this feature start with no recorded days.** `full` is not evidence: a windowed build is registered
as `full` today (Problem, 1). The owner declares the days of an existing table once, with an explicit command, as
`adopt` does for tables.

A model cannot be `interval` if it sets `partition_expiration_days`: the warehouse would drop days that stay recorded.
A promotion that clones the table into another project copies its rows of `_intervals`, with the new creation time.

### 3. Whose days count

Two builds of one day are the same only if they read the same data. So:

- a day counts only when every `interval` ancestor holds it, extended by the model's `lookback`, and every other virtual
  table above is complete;
- **below a model that dbt-virtual does not build, days never count for another environment.** Nothing says what that
  model held. The table keeps the environment in its name, as PR 51 does (`_built_from_other_data`), and production
  builds its own.

**A build never writes days into a table that another persistent environment points at.** An unchanged model has the same
table in a PR and in production, so filling it from the PR would change production with no promotion. The PR reuses that
table as it is. Only `run` in the environment itself writes there.

### 4. The dates leave the fingerprint

A new setting names the vars that carry the window:

```yaml
vars:
  dbt_virtual:
    interval_vars: {start: backfill_start, end: backfill_end}
```

For `interval` models, the compile that computes fingerprints gives those vars two fixed dates, and the build gives them
the real ones: one table per code, whatever the window. `build` already compiles separately from building, so this adds
no dbt invocation. Every other kind keeps the window in its name:

- `rebuild` and `preview_only` tables, in every environment and every entry point, not only in PR environments;
- virtual views and routines that render a window var. Their SQL is stored with its dates and replayed on promotion, so
  a view without its window in the fingerprint would reach production filtered to the PR's days. Everything below such a
  view keeps the window too, so a project gains only after moving the window out of its views.

The setting is opt-in. Turning it on renames once every `interval` table whose SQL holds the window.

### 5. Promotion

`promote` works out, for each table of the release, the days from `start` to today that are missing:

1. **Nothing missing**: it moves the views. No table is built (SQLMesh calls this a virtual update).
2. **Days missing**: it changes nothing, lists the model and its missing ranges, and exits with an error.
3. **`promote --fill`**: it first completes the release **in the environment that built it**, and then promotes the
   completed release. Production shows the old version until then.
4. **An incomplete `preview_only` table**: always refused, also with `--fill`. The message names the command that builds
   the whole model.

Filling in the release's own environment matters. By default `ref()` reads the views of the current environment, so a
fill that ran as production would build a changed child from the **old** parent. It also gives a windowed `rebuild` table
a new release row that points at the complete table.

One dbt run has one start and one end, and models can miss different days. A fill makes one run per continuous range
that covers what is missing, which can build again some days that exist. `plan` shows the ranges first, and
`--max-fill-days` stops a fill that is larger than expected.

`virtual_promote` makes the same check when it is run without the CLI. Rollback only moves views and lists tables with
missing days.

**[open] B. Refuse by default, or fill by default?** The proposal is to refuse, because a fill spends warehouse money
that the person who typed `promote` may not expect.

### 6. Closing today's gap first

Before any of this, a build whose `--vars` hold a value that looks like a date is registered as `partial`, unless the
var is listed in a new `complete_build_vars`:

- it applies to a table, view or routine the build **creates**. A scheduled run that adds days to a complete table with
  dates in `--vars` leaves it `full`; otherwise PRs would stop cloning production tables;
- virtual views get a `build_quality` too. Today they have none, and the guard reads none as full;
- the package's own vars (`_dbt_virtual_*`) are exempt: a release id can look like a date.

It is a rule about the value because the package cannot know which vars are windows. Not caught: a window given as a
number (`days: 3`), by an environment variable, or in `dbt_project.yml`. Those still need `partial_build_vars` or
`_dbt_virtual_partial`.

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

**That project gains nothing from filling days until its models in between are virtual.** All 13 models are below a
model that dbt-virtual does not build (a view or a function), so by section 3 the days a PR builds do not count for
production. All 13 also have a preview-only model above them. In order:

1. make the views and functions between them virtual, and move the window out of the views. How many of them render a
   window var was not counted;
2. then a change to one of the 13 lets production fill only what is missing;
3. a change to a preview-only model above still costs a whole build of that one.

Before that, it gains safety only: a windowed table is refused, with the reason.

### Sharing between PRs with different dates

The earlier recommendation was not to build it: 109 of those 127 tables depend on the window, so only 18 could be
shared by leaving the others alone (static count, 2026-12-29). That judged CI savings only, and assumed that a table the
window affects can never be shared. With days recorded, it can, if it is `interval`.

The conclusion for CI alone does not change: none of those 13 today, and 13 at most after step 1 above. The reason to
build this is promotion. Sharing between dates comes with it, and is not a separate step.

## Build or buy: dbt State

The question: use dbt State, the paid successor of state-aware orchestration, instead of building this? Pages read
2026-12-29. Nothing was installed or run, and no account was created. "Not stated" means not found on the pages listed
at the end of this section.

**Proposal: keep building, and do not replace dbt-virtual with it.** The two overlap on one thing, not running a model
again when nothing changed. dbt State does that better. It does not document what this spec is about: which days a
table holds, promotion that builds only the missing ones, environments behind views, and rollback. If the only goal were
a cheaper CI, dbt State would be the option to try first.

| | dbt State | dbt-virtual |
|---|---|---|
| Decides reuse by | hash of the parsed rendered SQL, **and** whether the data above changed (`lag_tolerance`, 45 minutes by default) [1] [2] | hash of the SQL, config and everything above it. It does not look at new data |
| What it reuses | skips the object in place, or clones a match from any environment; test results too [1] | the physical table itself, through a view. Tests run again |
| Promotion without rebuild | no promotion step is described. A production run can clone a match built elsewhere, such as in CI [1] | the views move, nothing is copied |
| Virtual environments | not stated. Each environment has its own objects, cloned or built | yes |
| Rollback | not stated | moves the views back to an earlier release, while its tables exist |
| Days held by a table | not stated, and nothing says that a table built over a window is known to be incomplete | this spec |
| Incremental model with new code | clones the production table and runs the new code on top [1] [3], as `SEED_INCREMENTAL` does | the same today; this spec records those days as `inherited` |
| dbt versions | built into dbt 1.13 and 2; a plugin for 1.9 to 1.12 [4] | dbt 1.8 and later 1.x for the CLI, not 2 (`pyproject.toml`, `dbt_project.yml`) |
| Warehouses | Snowflake, Databricks, BigQuery, Redshift [4] | BigQuery and Snowflake first, DuckDB, PostgreSQL, Databricks (experimental) |
| Needs at run time | a dbt platform account, a service token, and access to its servers [5]. Without them dbt builds everything as usual [1] [5] | nothing outside the warehouse |
| Who maintains it | the vendor | us |

**Dates.** A date rendered into the SQL changes the hash [1], so by that rule a CI build over 3 days should not match a
production build. That protects production, and also means the CI table is not used: the result this spec wants to
improve. Not tested, including the case where the date is read in a view above the model.

**What leaves the project.** The documentation lists last-modified timestamps and SQL hashes, says that SQL statements
are "processed", then hashed, and that only the hash is kept; no warehouse data is sent [1]. It does not say where the
hashing happens. The vendor's own agent skill (`using-dbt-state`, plugin version 1.5.1) says that the SQL **text** is
sent, hashed and discarded. So count on SQL text leaving the project. The service is operated by Fivetran, in one
multi-tenant instance in the US [1]. How long hashes and logs are kept is not stated.

**Price.** USD 0.094 per daily active target table [6]. A target table counts once per UTC day on which it is skipped,
cloned or has a test result reused. A full build does not count. Tests are **not** included in the price of the model:
each test is a target table of its own, so a model with two tests can count as three [6]. The same table in two schemas
counts twice. Self-hosted projects get 1,000 per month free [7]. Views: the vendor's skill says they are not billed, the
billing page does not mention them.

On the downstream project above (static count: 140 tables and incremental models, 21 seeds, 1,073 tests):

| Reused in one schema on one day | Target tables | List price |
|---|---|---|
| Every model and seed | 161 | USD 15.13 |
| Every model, seed and test | 1,234 | USD 116.00 |

These are ceilings for one schema and day, not a forecast. The first full reuse with tests would already pass the free
monthly allowance. The warehouse cost it would save was not measured, so whether it pays for itself is open.

**Where that project could use it.** Its repository and CI are on dbt 1.12, so the plugin and a token would be enough
there. Its nightly runs on a hosted runner, on dbt 1.12.5, which has no dbt State built in: `dbt-core` 1.12.5 does not
list `dbt-state` as a dependency on PyPI. The runner's public documentation does not say that a Python package or a
secret can be added, so a nightly on dbt State is **not verified**, and is a question for the runner's vendor.
dbt-virtual does not run there as it is either: that runner schedules dbt commands, not the `dbt-virtual` CLI.

**What would change this answer:** a CI measurement showing that dbt State saves more than it costs, or dbt State
documenting partial tables and promotion. Running both together is not tested: dbt-virtual names a table by its own
hash, and nothing says how dbt State treats a table whose name changes with its code.

**[open] C. Try dbt State in CI, next to dbt-virtual?** New organizations get 30 days free [7]. It needs an account and
the owner's agreement that SQL text goes to the vendor. The proposal is not to, unless CI cost becomes the goal.

Sources: [1] [About dbt State](https://docs.getdbt.com/docs/deploy/dbt-state-about),
[2] [`lag_tolerance`](https://docs.getdbt.com/reference/resource-configs/lag-tolerance),
[3] [`pre_clone`](https://docs.getdbt.com/reference/resource-configs/pre-clone),
[4] [Setup](https://docs.getdbt.com/docs/deploy/dbt-state-setup),
[5] [CI/CD](https://docs.getdbt.com/docs/deploy/dbt-state-cicd),
[6] [Usage and billing](https://docs.getdbt.com/docs/platform/billing/dbt-state-usage),
[7] [Trial and allowance](https://docs.getdbt.com/docs/deploy/dbt-state-trial).

## Alternatives

- **Buy dbt State instead.** See the section above.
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
| 1 | Dates in `--vars` make a build `partial`, views included; `virtual_promote` refuses it (section 6) | none |
| 2 | `interval` config, its checks, and the fill kind in `plan`. No change in behavior | none |
| 3 | A lease owned by the run, for every write to an `interval` table | 2 |
| 4 | `_intervals` records days; a command declares the days of an existing table; `status` shows them. Nothing reads them to decide | 3 |
| 5 | For `interval` models, recorded days replace `build_quality` in every reader; `promote` lists missing days and refuses | 4 |
| 6 | A build never writes into a table that another persistent environment points at | 5 |
| 7 | `interval_vars`: the dates leave the fingerprint of `interval` models; `build` fills one table per model | 5, 6 |
| 8 | `promote --fill` | 7 |

PR 1 is worth merging alone: it closes the two promotions shown in Problem. PRs 1 to 6 do not change any table name.
PR 7 must not come before 5 and 6: without the dates in the name, those two are what keeps a windowed build out of
production's tables.

Not in this plan: rebuilding days on request (SQLMesh calls it restatement), intervals shorter than a day, running
models on their own schedules, and changing any downstream project.

To settle while building:

- Does `CREATE OR REPLACE TABLE` change `creation_time` on BigQuery, Snowflake and the emulators? PR 4 relies on it.
- `is_incremental()` makes a model compile differently once its table exists (`docs/guides/how_it_works.md`, open
  there). Do two fixed dates give the same SQL before and after the first build? PR 7 needs a test for it.
- How many registry statements does PR 4 add on BigQuery? They must stay one per location, not one per model
  (`docs/decisions/20261104_batched_registry_writes.md`). Removing in on-run-start, not in a model's pre-hook, allows it.

## Verification

Each on real dbt-duckdb and on the BigQuery emulator, failing before its PR. The creation-time check of PR 4 can only be
tested on the emulator.

| PR | Test | Expected |
|---|---|---|
| 1 | The two promotions of 3 of 10 days in Problem, and one of a virtual view that renders the dates | all refused, production unchanged |
| 1 | A scheduled run adds days to a complete table with dates in `--vars` | still `full`, still cloned by PRs |
| 2 | Declare `interval` on a merge model, on one that reads itself, and on one with expiring partitions | all refused, with the reason |
| 3 | Two runs of one environment, and one with `--full-refresh`, write the same table | the second stops before it writes |
| 4 | Kill a build between the write and the registration, then retry; let a lease expire during a build | no day recorded that the table lacks |
| 5 | Promote with 3 of 10 days, then with 10; a full build made today with `lookback: 3` | refused with the 7 missing days listed; then no table is built; the last one is promoted |
| 6 | A PR builds an unchanged `interval` model over a window | production's table is not written |
| 7 | Plan the same code with two windows; the same with a view above that renders the window | one fingerprint; two fingerprints |
| 7 | Two PR environments with overlapping windows | one table that holds the days of both |
| 8 | A changed parent and child, 3 of 10 days, `--fill` | the child is built from the new parent; the result equals a build of all 10; production never shows a partial table |

For PR 8, also on one real downstream `interval` model in a sandbox: compare the filled table with a full build, with
`dbt-virtual diff`.
