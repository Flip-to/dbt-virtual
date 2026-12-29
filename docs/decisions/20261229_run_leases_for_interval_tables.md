---
status: accepted
kind: developer
who: "Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by Yuri Olive (the spec; the PR's own choices are pending its review)"
ticket: None
spec: docs/specs/20261229_interval_tracking.md
prs: [58]
---

# An `interval` table has one writer: a lease per run, and the model checks it before writing

## Context

Recorded days are only true if two writers never overlap. The build lease covers only tables a run is about to
create, and two runs of one environment share it (`20261228_build_leases_per_physical_table.md`, Impact).

## Decision

- Every run leases `table:<physical table>` of each selected `interval` model in `on-run-start`, as
  `run:<environment>:<invocation id>`. A new run of an environment takes over that environment's runs.
- The model runs `check_run_lease()` as a pre-hook: it stops when the lease row is no longer this run's, and renews
  it once half of `build_lease_minutes` has passed. A run that selects an `interval` model without the hook is
  refused.
- A run first looks for foreign leases on all its tables, and only then takes over the earlier runs of its
  environment, so a run that cannot start stops nobody. After a failed start the CLI deletes the leases of that
  run only (`DBT_VIRTUAL_RUN_ID` names it).
- `promote` holds the lease as `promote:<environment>:<lock owner>`. It takes it before it reads the release for good, audits
  and compares data, checks it again before the first view moves, and `virtual_release_lock` removes it. It lasts
  15 minutes, like the lock on the environment, not `build_lease_minutes`.

## Why

- The package has no hook of its own that runs before a model writes: a package cannot add model hooks to the
  project that installs it, and `ref()` is not called by every model. Refusing the missing hook keeps it from
  being silently absent.
- Renewing only past half of the lease keeps BigQuery DML on `_locks` out of the common case.

## Alternatives

- Check only in `on-run-start`: a run that was taken over would keep writing.
- Renew before every model: one DML statement per model on one table.

## Impact

- `interval` projects add one pre-hook. Nothing changes for models that declare nothing.
- dbt runs the root project's on-run-start hooks before a package's (dbt-core 1.12.6), so the project's own
  `on_run_start()` / `seed_incremental_clones()` hook takes the leases too, before it seeds or drops anything. Only the first of
  the two takes over earlier runs; the second stops when a newer run took a table in between.
- In on-run-end a run reads its leases once more. A table that a newer run took over is neither registered nor dropped,
  and if this run had written it, the run fails and its release is not completed.
- Cost, per physical schema of a run with `interval` models: two SELECTs, one DELETE and one MERGE on `_locks` at the
  start (one more SELECT in a `dbt-virtual build`, and one more when the project has its own hook), one SELECT at the end, then one SELECT per model
  (two with `registry_write_mode: per_model`), plus a MERGE and a SELECT when the lease is past its half. A promotion adds one MERGE
  and three SELECTs. The bytes billed were not measured. Projects without `interval` models send no extra statement.
- A promotion from another project only reads the source's leases, because it does not write that registry
  (`20261105_cross_project_promote_by_clone.md`): a run that starts there during the cloning is not stopped.
- Not covered: a statement already running when the lease is taken over, `promote --no-lock`,
  `build_lease_minutes: 0`, and writers outside dbt.

## Who

Developer decision by the agent (session 01JdL4wNRVUN2WxXaioqombc) while implementing PR 3 of the spec.
