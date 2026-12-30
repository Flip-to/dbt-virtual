# CI/CD & Production Workflows

This guide shows recommended GitHub Actions / GitLab CI patterns for running `dbt-virtual` across **Pull Requests**, **Staging**, **Zero-Rebuild Production Promotion**, and **Scheduled Garbage Collection**.

---

## 1. End-to-End CI/CD Flow

```mermaid
sequenceDiagram
    participant Dev as Developer PR 42
    participant STG as Staging CI (merge to main)
    participant WH as Warehouse (analytics_physical)
    participant PRD as Production (analytics)

    Dev->>WH: 1. dbt-virtual init-env --env pr_42 --from prod (0 compute)
    Dev->>WH: 2. dbt-virtual build --env pr_42 (only changed models built/cloned)
    Dev->>WH: 3. dbt-virtual drop-env --env pr_42 (on PR merge/close)

    STG->>WH: 4. dbt-virtual build --env staging --release $GIT_SHA
    STG->>WH: 5. dbt-virtual diff --fail-on-breaking
    STG->>PRD: 6. dbt-virtual promote --from staging --to prod --release $GIT_SHA --audit (0 rebuild!)
```

---

## 2. Pull Request Workflow (Ephemeral `pr_<number>` Environment)

When a developer opens Pull Request `#42`:
1. Bootstrap `analytics_pr_42` from `prod` in **zero compute**.
2. Build only the modified models (with incremental models automatically cloned from `prod` via `CLONE`).
3. Verify schema compatibility (`dbt-virtual diff`).

`dbt-virtual plan` and `build` pass `--env` to dbt as `--target`, so the CI job's `profiles.yml` needs an output named after the PR environment (for example, generate it in the job with the same settings as your CI output). Its `schema` only matters for non-virtual models; virtual objects go to `analytics_pr_42` (`<prod default schema>_<env>`). Because fingerprints no longer depend on the target's datasets, models unchanged in the PR are `REUSE` of prod's tables.

```bash
export PR_ENV="pr_${GITHUB_EVENT_NUMBER}"

# 1. Point the PR environment at prod in 0 compute
dbt-virtual init-env --env "${PR_ENV}" --from prod

# 2. Export live warehouse state so the planner knows which physical tables already exist
dbt-virtual status --env "${PR_ENV}" --base-env prod --output state.json

# 3. Inspect the plan (runs dbt compile --target "${PR_ENV}")
dbt-virtual plan --env "${PR_ENV}" --state-file state.json

# 4. Build in pr_42 (unchanged models are REUSED in 0 compute!)
dbt-virtual build --env "${PR_ENV}" --state-file state.json --release "pr_${GITHUB_EVENT_NUMBER}_${GITHUB_SHA::8}"
```

Do not select the environment with `--vars "{dbt_virtual: {environment: ...}}"`: `--vars` replaces the whole `dbt_virtual` mapping, dropping `physical_schema`, `env_schemas` and the rest. `dbt-virtual build --env` sets `_dbt_virtual_env` instead.

When the Pull Request is closed or merged, tear down the ephemeral environment:
```bash
dbt-virtual drop-env --env "pr_${GITHUB_EVENT_NUMBER}"
```

---

## 3. Staging Build & Zero-Rebuild Production Promotion

When code merges to `main`:

```bash
export RELEASE_ID="rel_${GITHUB_SHA::12}"

# 1. Acquire a concurrency lease lock on staging
dbt run-operation virtual_acquire_lock --args "{env: staging, owner: '${GITHUB_RUN_ID}', ttl_minutes: 30}"

# 2. Fetch live state (build compiles the project itself)
dbt-virtual status --env staging --base-env prod --output state.json

# 3. Build candidate release in staging
dbt-virtual build \
  --env staging \
  --state-file state.json \
  --release "${RELEASE_ID}"

# 4. Release staging lock
dbt run-operation virtual_release_lock --args "{env: staging, owner: '${GITHUB_RUN_ID}'}"

# 5. Audit & promote release to prod with zero table rebuild!
#    promote takes and releases the prod lease lock itself.
dbt-virtual promote \
  --from staging \
  --to prod \
  --release "${RELEASE_ID}" \
  --audit \
  --max-row-drop-pct 20.0 \
  --lock-owner "${GITHUB_RUN_ID}"
```

If the job already holds the `prod` lock (acquired with `virtual_acquire_lock`), pass the same owner with `--lock-owner`: with a different owner, `promote`'s own lock request loses to the older lease and fails.

### CI over a date window

A PR environment reuses the tables of a windowed build when the window is exactly the same. Set it from the day the
PR was opened, not from today: with today's date every table that is not
already built in full is rebuilt each day. For example, for the 7 days before
the PR was opened, with `start_date` listed in `partial_build_vars`:

```bash
START=$(date -u -d "${PR_CREATED_AT} -7 days" +%F)   # github.event.pull_request.created_at
dbt-virtual status --env "${PR_ENV}" --output state.json
dbt-virtual build --env "${PR_ENV}" --state-file state.json --vars "{start_date: ${START}}"
```

A table below a dbt model or snapshot that is not virtual is not shared: `build` does not build that model, so nothing
says which window it holds. Set `virtual_env: true` on the model to share the tables below it.
A snapshot cannot be virtual, so tables below one are never shared.

A date in `--vars`, or `--start` / `--end`, marks new objects `partial` also without `partial_build_vars`, but only the listed vars put the
window into the table's name. So list them: without that, a PR environment cannot reuse its own windowed tables.

A model without an end date in its SQL still reads the source data of the day it was built. These tables are marked
`partial`, so `promote` refuses them.

A table that is already built in full is used as it is, also in a build over a window. `dbt-virtual run` with a window
refuses an environment that uses such a table, because the window needs a table of its own:
`run --allow-changes` or `build --full-refresh` creates it.

### Staging as the base environment

PR environments can start from staging instead of prod: set `base_environment: staging` and list both in
`env_schemas`. `init-env` and `status` then read staging by default, and prod keeps its guards because it is
listed (`drop-env` and `init-env` refuse it, `dbt-virtual promote` audits it).

The base must be built in full. A staging built over a date window (`partial_build_vars`, `--start` / `--end`, or any
date in `--vars` that is not listed in `complete_build_vars`) or with `--empty` cannot be
one: its tables are marked `partial`, `init-env` refuses to start from it, and the PR builds
every table model, also the unchanged ones, unless another PR environment built them over exactly the same window
(which needs `partial_build_vars`: `--start` / `--end` alone are not part of the table's name).

---

## 4. Scheduled Janitor Garbage Collection

Run a daily or weekly scheduled job to clean up old physical tables outside your retention policy (`retention_releases: 5`, `retention_days: 7`):

```bash
dbt-virtual gc --retention-releases 5 --retention-days 7
```
