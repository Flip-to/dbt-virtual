---
status: accepted
kind: developer
who: "Developer: Yuri Olive"
ticket: None
spec: None
prs: [46]
---

# A build leases the incremental tables it is about to create

## Context

`seed_incremental_clones` drops an incremental physical table that exists but is in no registry row: it is what a
failed build leaves behind (a clone without its delta). A table gets its registry row when it is complete (in
on-run-end; after the model in `per_model` mode), so the table of a build that is still running looks the same. With one `physical_schema` shared by several environments, a second
build of the same fingerprint dropped the first one's table, and both exited 0 (reproduced on the BigQuery emulator,
2026-12-28, `docs/findings/20261228_ci_only_readiness_review.md`).

## Decision

In on-run-start, before seeding, a run takes a lease on every unregistered incremental table it will create: a row of
`_locks` with key `table:<physical table>`, owner `env:<environment>` and `build_lease_minutes` (default 120) to
live. All tables go in one conditional statement, with the read-back of
`docs/decisions/20261105_lease_lock_single_statement_acquire.md`. Then it reads the registry again. on-run-end
deletes the leases after the registry rows are written.

- Another environment holds a live lease: the run fails before it touches any table it wanted to create, and names the holder.
- The table is registered by the time the lease is taken: it is used, not dropped.
- Unregistered and leased by this run: a real leftover, dropped and seeded again as before.

## Why

The lease is the only thing that tells "failed" from "still running", since neither has a registry row. The owner is
the environment, not the process, because CI cancels builds: the next push of the same PR must not wait for the
cancelled run's lease.

## Alternatives

- Register a `building` row in `_environments` first: every reader of the registry (promote, gc, status) would have
  to learn to skip it.
- Wait for the other build: Jinja has no sleep, and a waiting job costs CI minutes. The run fails and is retried.
- Build into a private table and rename: the second build would still do all the work. Whether BigQuery can
  swap a clone into an existing name in one step was not verified.

## Impact

- Per physical schema, counted from the code and not timed, on BigQuery, Snowflake and Databricks (DuckDB and
  PostgreSQL send `INSERT ... ON CONFLICT` and one more `SELECT`): one `MERGE` and two `SELECT`s in runs that create a new
  incremental table (once per run: a second seeding hook skips what the first one handled), and one `DELETE` in every run that builds a virtual incremental (it also clears what a killed
  build of the same environment left).
- A build killed without on-run-end, or a `dbt build` (plain, or through `dbt-virtual dbt`) stopped by a
  warehouse error in on-run-start (`dbt-virtual build` and `run` release it), blocks other environments from the same new table until its lease ends.
- A base table marked `partial` is no longer cloned by the seeding hook: seeding now runs for every selected
  incremental, and the plan already refused such a base.
- `dbt-virtual build` always seeds through the package's hook, also when its plan says only `FULL_BUILD` (for example
  without `--state-file`): a new incremental is then cloned when the base environment has a full table of it.
- `dbt retry` after `dbt-virtual build` leases again: on-run-end leaves the failed incrementals in the var
  `_dbt_virtual_retry`, because dbt gives hooks an empty `selected_resources` in a retry (dbt 1.12.6, 2026-12-28).
- `dbt-virtual run --allow-changes` no longer seeds in a dbt call of its own; the build's hook does it.
- Not covered: a retry of a plain `dbt build` or of a partly successful microbatch model, `--full-refresh`, `table` models, two builds of one environment at once.

## Who

Developer decision: Yuri Olive, 2026-12-28, in chat: approved fixing the ranked gaps of the review, this one first.
The design was chosen by Claude (session 063ef052-160e-4993-bb03-b089ee12c219) and is open to review in the PR.
