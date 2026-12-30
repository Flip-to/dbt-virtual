---
status: accepted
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

Accepted by the owner on 2026-12-29, with the proposed answer to its three open choices, marked **A**, **B** and **C**
below. Each has its file in `docs/decisions/`. Other choices that outlive the spec get theirs in the PR that implements
them.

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

**A. History copied from production is kept and listed** (`docs/decisions/20261229_copied_history_is_promoted_and_listed.md`). Today an incremental model with a new fingerprint starts as a clone of
the production table (`SEED_INCREMENTAL`): old history made by the old code, new days by the new code, promoted as
`full`. This stays. Those days are recorded as `inherited`, and `promote` lists them. The stricter choice, to rebuild them,
was not taken.

### 2. Which days a table holds

Two rules keep everything else as it is today:

- **A table that was never tracked is judged by `build_quality`, as today.** A table is tracked when it is created with
  this feature on, and a marker says so for as long as it exists. A tracked table without any day holds none: it never
  falls back to `build_quality`. An older table stays untracked until a new version replaces it.
- **Below a model that dbt-virtual does not build, `interval` has no effect**, and `plan` says so. Nothing knows what that
  model held, so days built in one environment prove nothing in another. A build without a window can be promoted as
  today, and a windowed one keeps its environment in the table's name, as PR 51 does (`_built_from_other_data`).

For the other `interval` models, `_intervals` becomes the record of days per physical table: one row per continuous range
`[start, end)` in UTC days, with when it was built (`built_at`), `origin` (`built` or `inherited`) and
`table_created_at`. The range is what the window vars hold at run time, wherever they are set, defaults included, up to
the last day that had ended when the run started. With no value set, a run that creates or replaces the table records
every day from `start`; on an existing tracked table such a run is refused, because nothing says which days it writes. A run with `--empty` or `_dbt_virtual_partial` removes the days it
writes and records none.

A clone of production takes over its recorded days, as `inherited`. If the source was never tracked but is `full`, the
days from `start` to the last day that had ended when the source was last written (its last modified time, or its last successful run where the
warehouse has none) are `inherited`: that trusts `full` exactly as promotion does today, and
`promote` lists them (choice A).

| How a record could go stale | Answer |
|---|---|
| A build overwrites days and stops before it registers | The days a run will write are removed in on-run-start and added in on-run-end after it succeeds. A crash leaves days missing, never days too many |
| A run creates or replaces the table (`--full-refresh`, or the table is gone) | All its rows are removed in on-run-start, not only the days of the window; the marker stays. `gc` deletes the rows of the tables it drops |
| `dbt retry` | Hooks get no selection in a retry. The removal uses the list of failed models that `dbt-virtual` passes (`_dbt_virtual_retry`); a plain `dbt retry` without it stops with a message |
| Two builds overlap | A new lease, below |
| An older package version writes the table | If it replaces the table, `table_created_at` no longer matches and the rows are ignored. DuckDB and PostgreSQL give no creation time, and an older version that only adds data is not caught anywhere: upgrade every writer first |

PR 51 met the first, third, fourth and fifth of these and dropped its record of windows because of them
(`docs/decisions/20261228_reuse_partial_tables_of_the_same_window.md`, Alternatives).

**A day is recorded only if what the run read was complete for it**: every `interval` parent held that day, extended by
the model's `lookback` (days before the parent's own `start` are not required), and every other virtual parent was
complete **at that moment**. A parent completed later does
not make the child right. For the same reason, a day stops counting when an `interval` parent builds that day again after it.
Later changes in parents without recorded days are not tracked, as today.

**Built is not the same as settled.** `lookback: N` means data can arrive N days late. A day still inside the lookback
counts as present, and the next fill builds it again. A day that has left the lookback counts only if it was built at
least N days after it. So a full build made today is complete today, and a candidate built a month ago must refresh the
days that were recent back then.

**The lease.** Today's build lease covers only the incremental tables that a run is about to create, not a registered
table and not `--full-refresh`, and two builds of one environment share it
(`docs/decisions/20261228_build_leases_per_physical_table.md`, Impact). Every write to an `interval` table needs one:

- its owner is the environment **and** the run. A new build of the same environment still takes it over at once, so a
  push never waits for a cancelled CI run, as that decision wanted. It cannot take one held by `promote`;
- a run checks that it still holds the lease before each model writes and before it records days. One that lost it stops;
- `promote` holds it from its check until the views have moved.

Not covered: a query already running in the warehouse when its lease is taken over.

A model cannot be `interval` if it sets `partition_expiration_days`: the warehouse would drop days that stay recorded.
A promotion that clones the table into another project copies its rows of `_intervals`, with the new creation time.

### 3. Who may write into a table

An unchanged model has the same table in a PR and in production, so filling it from the PR would change production with
no promotion. For tracked `interval` tables, the rule is:

- a table used by a persistent environment has one writer, whatever the order of promotions: the first environment of
  `interval_writers` that points at it. The default is the base environment, then the others of `env_schemas` in their
  order. A project whose base is staging sets `interval_writers: [prod, staging]`. So after staging is promoted to
  production, production writes and staging reuses;
- the same holds for a table of a release that can still be rolled back to;
- PR environments may fill any other table together;
- a windowed `--full-refresh` of a table that a persistent environment points at is refused, also for its writer.

### 4. The dates leave the fingerprint

A new setting names the vars that carry the window:

```yaml
vars:
  dbt_virtual:
    interval_vars: {start: backfill_start, end: backfill_end}
```

An `interval` model is then hashed from its SQL compiled with two fixed dates, and built with the real ones: one table
per code, whatever the window. The other models still need the real dates in their hash, so a project that uses this
setting pays one more `dbt compile` in each command that computes fingerprints (`plan`, `build`, `run`, `promote`).

**Every other kind keeps today's names**: dates that a model renders stay in its fingerprint, and PR environments add the
window as PR 51 does. This includes virtual views and routines. Their SQL is stored with its dates and replayed on
promotion, so a view without its window in the fingerprint would reach production filtered to the PR's days.

A fingerprint includes the parents' fingerprints. So an `interval` model below **any** model that renders the window, a
view, a `rebuild` or a `preview_only` one, still gets one table per window. A project gains only after moving the window
out of those models.

Naming the vars only lets dbt-virtual record days. Taking the dates out of the fingerprint is a second switch
(`fingerprint_without_interval_vars: true`), because it renames once every `interval` table whose SQL holds the window.

### 5. Promotion

For each tracked table **whose pointer would change**, `promote` works out the days from `start` to today that
are missing. A table that production already uses is only listed when it is behind: the release does not change it.

1. **Nothing missing**: it moves the views. No table is built (SQLMesh calls this a virtual update).
2. **Days missing**: it changes nothing, lists the model and its missing ranges, and exits with an error.
3. **`promote --fill`**: it first completes the release **in the environment that built it**, and then promotes the
   completed release. Production shows the old version until then.
4. **An incomplete `preview_only` table, or an incomplete `interval` one below a model that is not virtual**: always
   refused, as today, also with `--fill`. The message names the command that builds the whole model.

Filling in the release's own environment matters. By default `ref()` reads the views of the current environment, so a
fill that ran as production would build a changed child from the **old** parent. It also gives a windowed `rebuild` table
a new release row that points at the complete table.

One dbt run has one start and one end, and models can miss different days. A fill makes one run per continuous range
that covers what is missing, which can build again some days that exist. `plan` shows the ranges first, and
`--max-fill-days` stops a fill that is larger than expected.

`virtual_promote` makes the same check when it is run without the CLI. Rollback only moves views and lists tables with
missing days.

**B. Refusing is the default** (`docs/decisions/20261229_promote_refuses_missing_days.md`), because a fill spends
warehouse money that the person who typed `promote` may not expect.

### 6. Closing today's gap first

Before any of this, a run whose `--vars` hold a value that looks like a date counts as windowed, unless the var is listed
in a new `complete_build_vars`. What it does to a table depends on the result:

- a windowed run that creates or replaces a table, view or routine makes it `partial`;
- any run that only adds to an existing table keeps its quality. `full` stays `full`, or PRs would stop cloning
  production's tables after a scheduled run with dates. `partial` stays `partial`, also after a run without a window:
  today that run makes it `full` without its history;
- so a build without a window does not add to a `partial` table: it stops and asks for `--full-refresh`, which
  rebuilds it (a tracked `interval` table is filled instead). The owner chose asking over replacing it by itself on
  2026-12-29;
- virtual views and routines get a `build_quality` too. Today views have none, and the guard reads none as full. One
  marked `partial` is deployed again by the next build without a window, although its fingerprint did not change;
- the package's own vars (`_dbt_virtual_*`) are exempt: a release id can look like a date. Corrected on 2026-12-29 by the
  owner: `--start` / `--end` are not exempt, they count as a window.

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
model that dbt-virtual does not build (a view or a function), so by section 2 the declaration has no effect on
them yet. All 13 also have a preview-only model above them. In order:

1. make the views and functions between them virtual, and move the window out of every model above them that renders it,
   the preview-only ones included. How many do was not counted, and for those that merge by key it may not be possible;
2. then a change to one of the 13 lets production fill only what is missing;
3. a change to a preview-only model above still costs a whole build of that one.

Before that, it gains only PR 1: a windowed table is refused, with the reason.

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

**Decision: keep building, and do not replace dbt-virtual with it.** The two overlap on one thing, not running a model
again when nothing changed. dbt State does that better. It does not document what this spec is about: which days a
table holds, promotion that builds only the missing ones, environments behind views, and rollback. If the only goal were
a cheaper CI, dbt State would be the option to try first.

| | dbt State | dbt-virtual |
|---|---|---|
| Decides reuse by | hash of the parsed rendered SQL, **and** whether the data above changed (`lag_tolerance`, 45 minutes by default) [1] [2] | hash of the SQL, config and everything above it. It does not look at new data |
| What it reuses | skips the object in place, or clones a match from any environment; test results too [1] | the physical table itself, through a view. No test results: tests run only for the models it builds |
| Promotion without rebuild | no promotion step is described. A production run can clone a match built elsewhere, such as in CI [1] | the views move, nothing is copied |
| Virtual environments | not stated. Each environment has its own objects, cloned or built | yes |
| Rollback | not stated | moves the views back to an earlier release, while its tables exist |
| Days held by a table | not stated, and nothing says that a table built over a window is known to be incomplete | this spec |
| Incremental model with new code | clones the production table and runs the new code on top [1] [3], as `SEED_INCREMENTAL` does | the same today; this spec records those days as `inherited` |
| dbt versions | built into dbt 1.13 and 2; a plugin for 1.9 to 1.12 [4] | dbt 1.6 to 1.x, not 2 (`dbt_project.yml`) |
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

**C. No dbt State trial now** (`docs/decisions/20261229_no_dbt_state_trial_now.md`). New organizations get 30 days free
[7], but it needs an account and an agreement that SQL text goes to the vendor. Revisit if CI cost becomes the goal.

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
| 2 | `interval` and `interval_vars` config, their checks, and the fill kind in `plan`. No change in behavior | none |
| 3 | A lease per run, for every write to an `interval` table and during `promote` | 2 |
| 4 | `_intervals` records days; `status` shows them. Nothing reads them to decide | 3 |
| 5 | `promote` lists missing days and refuses; every other reader of `build_quality` (planner, seeding, deferral, rollback) uses the days of a tracked table | 4 |
| 6 | Who may write into a table (section 3) | 5 |
| 7 | `fingerprint_without_interval_vars`: the dates leave the fingerprint of `interval` models; `build` fills one table per model | 5, 6 |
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
| 1 | A scheduled run adds days to a complete table with dates in `--vars`; a second windowed push to a partial one; a dated run of a `table` model; a build without a window over a partial table and a partial view | `full` and still cloned by PRs; `partial`; `partial`; the table: stops until `--full-refresh`; the view: replaced, then `full` |
| 2 | Declare `interval` on a merge model, on one that reads itself, and on one with expiring partitions | all refused, with the reason |
| 3 | Two environments write the same table, one with `--full-refresh`; two runs of one environment; a build during `promote` | the second stops before it writes; the first stops and records nothing; the build stops |
| 4 | Kill a build between the write and the registration, then retry; let a lease expire; a windowed `--full-refresh` over 10 recorded days; a child built from a windowed parent; an `--empty` build | no day recorded that the table lacks, or that was read from an incomplete parent |
| 5 | Promote with 3 of 10 days, then with 10; a full build made today with `lookback: 3` | refused with the 7 missing days listed; then no table is built; the last one is promoted |
| 5 | A parent and child with the same `start`, the child with `lookback: 3`, built whole | promoted |
| 5 | Kill a windowed `--full-refresh` of a complete table, then promote it | refused: it holds no day |
| 5 | The first new version of an untracked table | promoted, its history listed as `inherited`; days that production lacks are listed as missing |
| 5 | A release with an unchanged table that misses yesterday; a full build in staging below a non-virtual model | both promoted, the first with a warning |
| 6 | A PR builds an unchanged `interval` model over a window; one release is promoted to staging, then to production, then to a third environment, then production's `run` adds a day | production's table is not written by the PR; the day is added |
| 7 | Plan the same code with two windows; the same with a view or a table above that renders the window | one fingerprint; two fingerprints |
| 7 | Two PR environments with overlapping windows | one table that holds the days of both |
| 8 | A changed parent and child, 3 of 10 days, `--fill` | the child is built from the new parent, also its first 3 days if that parent was incomplete; the result equals a build of all 10; production never shows a partial table |

For PR 8, also on one real downstream `interval` model in a sandbox: compare the filled table with a full build, with
`dbt-virtual diff`.
