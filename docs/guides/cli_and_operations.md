# CLI & Lifecycle Operations Reference

`dbt-virtual` can be operated either through the **`dbt-virtual` Python CLI** (recommended) or directly via **`dbt run-operation`** macros.

Every subcommand accepts the global flag `--project-dir <path>` (default: current directory) before the subcommand name, e.g. `dbt-virtual --project-dir ./analytics plan --env staging`.

!!! note "`--env` is also the dbt target for `plan`, `build` and `run`"
    `plan`, `build` and `run` pass `--target <env>` to every dbt command they run, so `profiles.yml` needs an output with the environment's name (`staging`, `prod`, `pr_42`, ...). The other subcommands run `dbt run-operation` with your profile's default target. For a PR environment, write an output named after it in the CI job's `profiles.yml`.

---

## 1. CLI Subcommands (`dbt-virtual`)

### `dbt-virtual plan`
Runs `dbt compile --target <env>` (unless `--skip-compile`), computes Merkle-DAG fingerprints from `target/manifest.json`, writes `.dbt_virtual/fingerprints.json`, and classifies each virtualized node (`REUSE`, `SEED_INCREMENTAL`, `FULL_BUILD`, `ROUTINE_DEPLOY`).

```bash
dbt-virtual status --env staging --base-env prod --output state.json
dbt-virtual plan --env staging --state-file state.json
```

| Flag | Default | Description |
|---|---|---|
| `--env` | `"staging"` | Target virtual environment name (also used as the dbt `--target`). |
| `--state-file` | `None` | JSON file from `dbt-virtual status --output state.json` with live warehouse pointers. Without it, nothing is classified `REUSE` or `SEED_INCREMENTAL`. A physical table is only `REUSE` when it exists **and** the registry points at it (`registered_physical_tables`), so a table left by a failed build is rebuilt. |
| `--skip-compile` | `False` | Reuse the existing `target/manifest.json`. |
| `--known-schema` | none | Repeatable. Extra schema names to strip from SQL before hashing. Rarely needed now that ref locations are stripped automatically; see [How It Works](how_it_works.md) for when it still is. |
| `--defer`, `--state <dir>`, `--defer-state <dir>` | none | Same as on `build`, for the compile. |
| `--format` | `"text"` | Output format: `"text"` or `"json"`. |

The base environment for `SEED_INCREMENTAL` detection is the `base_env_state` of the state file (`status --base-env`); there is no `--base-env` flag on `plan`.

---

### `dbt-virtual build`
Computes fingerprints, syncs views for `REUSE` models in **zero compute**, seeds incremental clones, invokes `dbt build` only for models that require `FULL_BUILD`, `SEED_INCREMENTAL`, or `ROUTINE_DEPLOY`, and completes the release.

```bash
dbt-virtual build \
  --env staging \
  --state-file state.json \
  --release v2026.10.27
```

What it runs, in order. Every dbt call gets `--target <env>` and the same `--vars` (`_dbt_virtual_fps`, `_dbt_virtual_env`, `_dbt_virtual_release`, and `_dbt_virtual_start` / `_dbt_virtual_end` when set), so node schemas and aliases match what dbt builds:

1. `dbt compile` (unless `--skip-compile`), fingerprints, plan.
2. In dbt's `on-run-start`, with `--release`: stops when the release was already promoted without the current version of a selected object. Then incremental seeding: leases the new incremental tables and clones the base environment's table for every selected new incremental that has a complete one there. That includes a model planned as `FULL_BUILD` only because there was no `--state-file`; `--full-refresh` clones nothing, and on BigQuery a model whose partitioning or clustering changed is built in full. The build stops here, before any view changes, when another environment is building one of those tables (see [`build_lease_minutes`](configuration_reference.md#build_lease_minutes)), or when it has no window and would only add to a `partial` incremental table (see [`complete_build_vars`](configuration_reference.md#complete_build_vars)).
3. View sync for `REUSE` tables, also in `on-run-start`: re-points their environment views and pointers.
4. `dbt build --select <models to build>`; steps 2, 3 and 5 are hooks of this one call. Your `--select` / `--exclude` only narrow the planned models.
5. Release snapshot, in `on-run-end`, when `--release` is set and no node failed: adds every other virtual node's current pointer to the release, so the release describes the whole environment. A release that was already promoted gets no new object.

If nothing needs building, there is no `dbt build`: `dbt run-operation virtual_finalize_plan` does the release check of step 2, and steps 3 and 5.

| Flag | Default | Description |
|---|---|---|
| `--env` | `"staging"` | Target virtual environment to build (also used as the dbt `--target`). |
| `--release` | `""` | Release identifier recorded in `_releases` and `_environments`. Changed code or a new object needs a new one once the release was promoted. |
| `--state-file` | `None` | Warehouse state from `dbt-virtual status --output`, used to skip `REUSE` models. |
| `--select` | `None` | dbt `--select` expression that narrows the plan: only planned models it matches are built. State selectors (`state:modified+`) work with `--state`. |
| `--exclude` | none | Repeatable. dbt `--exclude` expression, removed from the plan the same way and passed to `dbt build`, so it can also leave out tests. |
| `--defer` | `False` | Passed to `dbt compile`, `ls` and `build`. An unselected parent is read from the shared physical table when any environment has finished a full build of its current version, through this environment's view when that view shows the same table, and otherwise from the relation the `--state` manifest names. A table that is still being built, or was built over a window or with `--empty`, is read only when this environment's own view already shows it; with no other relation to read, the model stops with an error. A *view* built this way can break later: `gc` may drop the parent's table once no other environment uses it. Before you `promote` a view or routine built this way, the target must already have the parent in a compatible version, because the release does not contain it. `dbt retry` does not defer this way: run `build` again. |
| `--state <dir>`, `--defer-state <dir>` | `None` | Passed to `dbt compile`, `ls` and `build`. A relative path starts at the project directory. |
| `--indirect-selection` | dbt's default | Passed to `dbt build`. |
| `--fail-fast` | `False` | Passed to `dbt build`. |
| `--full-refresh` | `False` | Plan every table/incremental model as `FULL_BUILD` and pass `--full-refresh` to dbt. |
| `--start` | `None` | Optional interval start timestamp/date, noted in `_intervals`. It does not set the [`interval_vars`](configuration_reference.md#interval_vars), and a run with it records no days of `interval` tables. The tables, views and routines the run creates are `partial`, so `promote` refuses them (see [`complete_build_vars`](configuration_reference.md#complete_build_vars)). |
| `--end` | `None` | Optional interval end timestamp/date, noted in `_intervals`. Same effect as `--start`. |
| `--skip-compile` | `False` | Reuse the existing `target/manifest.json`. |
| `--known-schema` | none | Same as on `plan`. |

The clone source is `vars.dbt_virtual.base_environment`; `build` has no `--base-env` or `--dry-run` flag. Use `dbt-virtual plan` to preview.

---

### `dbt-virtual dbt <dbt args...>` (passthrough)

Runs any dbt command with the Merkle fingerprints computed in Python, so a plain `build` / `run` / `test` / `ls` / `seed` / `snapshot` / `compile` / `run-operation` names physical tables exactly like `dbt-virtual build` does, except in a PR environment over a date window (`partial_build_vars`): there `build` puts the window into the name, and this command and `--print-fps` do not, so their tables are not shared. dbt generates aliases while parsing (`execute` is False), where Jinja cannot see parents, so only fingerprints passed in from outside can put them in a name ([tech debt](../tech_debt/bare_dbt_run_parse_time_fingerprint.md)).

```bash
dbt-virtual dbt build --target staging --select state:modified+ --vars '{start_date: 2026-01-01}'
dbt-virtual dbt --env pr_42 run --target ci          # --env sets _dbt_virtual_env
```

- It compiles once with the same `--target` / `--vars` / `--profiles-dir` and deferral options (`--defer`, `--state`, `--defer-state`), never your selection, computes the fingerprints, and runs dbt with `_dbt_virtual_fps` merged into your `--vars` (your vars are kept; dbt-virtual's win on a clash). `--env NAME` and `--no-cache` go right after `dbt`; everything after is passed to dbt untouched. `--favor-state` reaches dbt but not that compile, and prints a warning: with it, a model that reads its parent's columns while compiling can be named after other SQL than it runs.
- `.dbt_virtual/fingerprints.json` is reused (no compile) while the project files, target, vars, profiles, deferral options and their state manifests, `DBT_*` environment and the manifest checksum are unchanged. `--no-cache` forces a compile. Status lines go to stderr, so `dbt ls --output json` stays parseable on stdout.
- `deps`, `clean`, `init`, `debug` and `parse` run as-is. dbt's exit code is returned unchanged.
- Docker / CI entrypoint: `ENTRYPOINT ["dbt-virtual", "dbt"]`, then `docker run image build --target prod`. Without the CLI, use the environment variable below.

### Plain `dbt run` through an environment variable

```bash
export DBT_VIRTUAL_FPS=$(dbt-virtual plan --env staging --print-fps)   # compact JSON {model: fingerprint}
dbt run --target staging
```

`--print-fps` prints only the JSON on stdout (dbt's compile output stays off it). `get_fingerprint` reads `DBT_VIRTUAL_FPS` when `_dbt_virtual_fps` is not set, and `env_var` is allowed while dbt parses, so aliases include parent fingerprints. `require_cli_fingerprints` accepts this source. Recompute it whenever a model changes: a stale value names tables from the old fingerprints.

### `dbt-virtual diff`
Performs AST-level and manifest-level column schema diffing between a base `manifest.json` (e.g. `prod`) and a candidate `manifest.json` (`staging`). Each column change is `ADDED`, `DROPPED`, `TYPE_WIDENED` (compatible widening such as `INT64 -> NUMERIC / FLOAT64 / BIGNUMERIC`, `DATE -> DATETIME / TIMESTAMP`, `STRING(n) -> STRING`; synonyms like `INT == INT64` are not changes) or `TYPE_CHANGED`. A model is **`BREAKING`** when it was removed or has a `DROPPED` / `TYPE_CHANGED` column, otherwise **`NON_BREAKING`**.

```bash
dbt-virtual diff \
  --base-manifest prod_manifest.json \
  --target-manifest target/manifest.json \
  --fail-on-breaking
```

`--target-manifest` defaults to `target/manifest.json`; `--fail-on-breaking` exits with code `2` on breaking changes; `--format json` prints JSON.

---

### `dbt-virtual audit`
Runs the pre-promotion warehouse quality gate (`virtual_audit` macro), verifying that:
1. Every candidate physical table in the release is non-empty (unless `--allow-empty` is passed).
2. No model's row count dropped by more than `--max-row-drop-pct` compared to `--to` (`prod`).

On BigQuery the row counts come from the dataset's `__TABLES__` metadata, because `COUNT(*)` fails on tables created with `require_partition_filter = true`; other adapters use `COUNT(*)`.

```bash
dbt-virtual audit \
  --from staging \
  --to prod \
  --release v2026.10.27 \
  --max-row-drop-pct 15.0
```

---

### `dbt-virtual diff-data`
Row-level diff of each model's candidate table (`--from`, or `--release`) against the table `--to` points at (`virtual_data_diff` macro). It reports rows only in the candidate, rows only in the target and changed rows, with per-column mismatch counts, the segments that were drilled and a sample of keys.

```bash
dbt-virtual diff-data --from staging --to prod --release v2026.11.05 \
  --select orders+ --max-mismatch-pct 2.0 --format json
```

| Flag | Default | Description |
|---|---|---|
| `--from` / `--to` / `--release` | `staging` / `prod` / none | Candidate and baseline; `--release` diffs that release instead of `--from`. |
| `--select` | all | dbt selector limiting the models. |
| `--max-mismatch-pct` | none (report only) | Exit non-zero when a model's mismatch percentage is higher. |
| `--threshold` | `10000` | A range with at most this many rows is joined instead of split. |
| `--branching` / `--max-depth` | `16` / `8` | Sub-ranges per split and the maximum number of splits down one path. |
| `--sample-limit` | `10` | Sample rows per model. |
| `--exclude-columns` | none | Comma separated columns to ignore (load timestamps). Adds to each model's `diff_exclude_columns`. |
| `--where` / `--window-days` | none | Bound both sides (`--window-days N` keeps the last N days of the partition column). |
| `--format` | `text` | `json` prints the summary that the macro logs as `DBT_VIRTUAL_DIFF_JSON:{...}`. |

Per-model config (in `config()` or `meta`): `unique_key` or `diff_key` (a string or a list: every entry is joined on, so composite keys work; range bisection uses the first numeric entry, e.g. `id` for `[event_date, id]`; with no numeric entry the differing segments are joined whole, which is slower on big partitions; the summary reports `bisect_key`), `diff_exclude_columns`, `diff_where`, `diff_window_days`, and `diff_partition_by` (`{field, data_type}`) when `partition_by` is not set (BigQuery's `partition_by` is used otherwise). A model without a key is checksummed per segment only: it is reported as differing with an upper bound, without row detail.

`promote --data-diff [--max-mismatch-pct X]` runs the same diff against `--to` after the audit and before repointing anything; above the threshold the promotion stops.

Cost: see "Data diff" in [How it works](how_it_works.md).

---

### `dbt-virtual promote`
Executes zero-rebuild promotion from `--from` (`staging`) to `--to` (`prod`):
1. Compiles the project for `--to` and passes the expected fingerprints to `virtual_promote` (see the guards below).
2. Takes the lease lock on `--to` in `_locks` (skip with `--no-lock`); it is released when the promote finishes, is refused or fails (the CLI releases it after a failed run-operation, so a retry needs no `--no-lock`).
3. **Refuses, before changing anything**, a release that is partial, unsealed or built from other code (guards below).
4. Runs `virtual_audit` (row counts and, on BigQuery, partition coverage) when `--audit` is on; it is on by default when `--to` is the base environment or is listed in `env_schemas`.
5. Verifies all physical tables of the release exist in `physical_schema`.
6. Skips objects whose fingerprint is already active in `--to` (partial promotion), except a view or routine that `--to` holds as `partial`.
7. Deploys **environment views first**, then **routines in DAG order** (each after the views and routines it reads; at equal depth UDFs, then table functions, then procedures), each into the target environment's schema for its custom schema.
8. **Demotes** (`DROP VIEW` / `DROP FUNCTION` / ...) objects active in `--to` that are not in the release **and** are no longer virtual nodes in the project.

With `physical_schemas_by_location`, every location is locked first, then steps 3 to 5 run in all of them before one changes, so a refusal in one location leaves the others as they were.

**Promotion guards** (an incomplete table never reaches `--to`):

- **Fingerprint**: every release row must have the fingerprint of the code compiled for `--to` (a windowed build renders other SQL, so it and its descendants differ). Macro argument `expected_fps_json`, always set by the CLI.
- **Partial**: `sync_env_view` marks rows `build_quality = 'partial'` when dbt runs with `--empty`, when a var listed in `vars.dbt_virtual.partial_build_vars` is set, or when `_dbt_virtual_partial: true`. A build with a date in `--vars`, or with `--start` / `--end`, also marks the objects it creates ([`complete_build_vars`](configuration_reference.md#complete_build_vars)). A later build without a window deploys such views and routines again and stops at such incremental tables until `--full-refresh`. Partial rows are refused, and so is a complete release when a later run rebuilt one of its tables over a window (for example `run --start` on a `table` model; run that model again without the window). `plan` / `build` never clone a partial table. They reuse one only in a PR environment and for exactly the same window, which is part of the table's name there when `partial_build_vars` names its vars (`status --output` exports `partial_physical_tables`).
- **Sealed**: `dbt-virtual build --release` seals the release (`_releases.sealed_at`) only after `dbt build` succeeded. A failed `build --release` of the same release removes its seal and marks the versions that failed. A later build seals no release of that environment with one of them until a `build --release` runs it successfully (a build without `--release` does not count): it stops with an error that names them and the command to run. A release that was already promoted keeps its versions: `build --release` stops before it builds anything when a selected object has another version now, or is not in the release. Use a new `--release` for changed code. When the release is promoted while the build runs, versions it does not have stay out of it and the build fails at its end; the seal stays, unless a version that the release holds failed or lost its table to a newer run. That check does not see a promotion that skips the fingerprint guard after the run has registered some of its versions: do not promote a release while it is being built. An unsealed release is refused unless `--allow-unsealed`. A release created before sealing existed has no seal; it is refused while `--require-sealed` is on (default). After checking its tables, seal it with `dbt run-operation virtual_seal_release --args '{release_id: v1}'` or pass `--no-require-sealed`.
- **Coverage** (BigQuery, part of `--audit`): the candidate must have every partition the current target table has, except `__NULL__`, `__UNPARTITIONED__` and partitions older than `--coverage-ignore-before` (or `vars.dbt_virtual.coverage_ignore_before`). Missing ranges are reported. Other adapters skip it; `--no-coverage-check` disables it.

```bash
dbt-virtual promote \
  --from staging \
  --to prod \
  --release v2026.10.27 \
  --audit \
  --max-row-drop-pct 15.0
```

| Flag | Default | Description |
|---|---|---|
| `--from` / `--to` | `staging` / `prod` | Source and target environments. |
| `--release` | required | Release to promote. |
| `--audit` / `--no-audit` | on when `--to` is the base environment or listed in `env_schemas` | Run the `audit` gate first. |
| `--max-row-drop-pct` | `100.0` | Row-drop threshold for `--audit`. |
| `--no-coverage-check` / `--coverage-ignore-before` | off / unset | Coverage part of the audit (BigQuery). |
| `--skip-fingerprint-check` | `False` | **Dangerous**: do not compare fingerprints with the code of `--to`. A windowed, `--empty` or other-branch build can then be promoted. |
| `--compile-target` / `--skip-compile` / `--known-schema` | `--to` / `False` / none | How the expected fingerprints are computed. |
| `--require-sealed` / `--no-require-sealed` | on | Also refuse releases that predate sealing. |
| `--allow-unsealed` | `False` | **Dangerous**: promote a release whose build did not finish. |
| `--data-diff` | `False` | Run the row-level `diff-data` against `--to` first. |
| `--max-mismatch-pct` | none | With `--data-diff`: stop when a model's mismatch percentage is higher. |
| `--no-lock` | `False` | Do not take the lease lock. |
| `--lock-owner` | `dbt-virtual-cli:<user>@<host>` | Lease owner. The default is stable per user and machine, so a promote that failed while holding the lock can be retried right away; in CI pass the job's own lock owner if it already holds the lock. |

---

### `dbt-virtual rollback`
Instantly repoints all views and redeploys all routines in `--env` (`prod`) to the target release (or the previous promoted release if `--to-release` is omitted). It takes the same lease lock as `promote` (`--no-lock`, `--lock-owner`) and first checks that every physical table of the target release still exists, failing before any change if `gc` dropped one. A legacy table left at the environment path by `adopt --keep-existing-table` is replaced by the view; the lock is released if the rollback fails. Undone releases are marked `rolled_back`, so running it again goes one more release back:

```bash
# Roll back prod to the immediately preceding release
dbt-virtual rollback --env prod

# Or roll back to a specific release ID
dbt-virtual rollback --env prod --to-release v2026.10.26
```

---

### `dbt-virtual status`
Queries `_environments` and the physical schema's table list via `virtual_export_state` and prints the live warehouse state, with the recorded days of each `interval` table when [`interval_vars`](configuration_reference.md#interval_vars) is set. `--output state.json` saves it for `plan --state-file` / `build --state-file`.

```bash
dbt-virtual status --env staging --base-env prod --output state.json
```

---

### `dbt-virtual init-env` & `dbt-virtual drop-env`
Bootstraps an ephemeral PR/developer environment in **0 compute** by promoting `--from`'s active pointers (views and routines) into it, and tears it down when the PR closes:

```bash
# Create analytics_pr_42 views pointing to prod's physical tables in 0 compute
dbt-virtual init-env --env pr_42 --from prod

# Drop the schema(s) of pr_42 and its _environments rows
dbt-virtual drop-env --env pr_42
```

`init-env` refuses `base_environment` and an environment listed in `env_schemas` once it has objects: it promotes with no audit, lock or seal check, so use `promote` there.

`drop-env` drops every schema the environment used (one per custom schema for a mapped environment) with `CASCADE`, and refuses to run when the environment is `base_environment`, when it is listed in `env_schemas` (a persistent environment; `--allow-listed` overrides), or when one of those schemas is `physical_schema` or belongs to another environment listed in `env_schemas`. Physical tables are never dropped; `gc` handles them. The environment's unpromoted releases become `expired` in `_releases`, so `gc` no longer keeps their tables; such a release can no longer be relied on for a later `promote`. A `build --release` of the environment under the same release name takes the expired rows out of the release: a version built again gets a new row, and the other rows move to `<release>:superseded`, where `gc` still finds their tables. Run `drop-env` again for an environment dropped by an older version, to expire its releases.

---

### `dbt-virtual gc`
Janitor garbage collector that finds and drops orphaned `<model>__<fp>` physical tables in `physical_schema` that are not referenced by any active environment in `_environments`, not within the last `retention_releases` releases **of any environment** in `_releases`, and older than `retention_days`. The days recorded for a dropped table go with it:

```bash
# Preview orphaned physical tables
dbt-virtual gc --dry-run --retention-releases 5 --retention-days 7

# Drop orphaned physical tables
dbt-virtual gc --retention-releases 5 --retention-days 7

# First drop unmapped environments (abandoned PRs) that nothing updated for 14 days
dbt-virtual gc --expire-env-days 14
```

`--expire-env-days` (or `vars.dbt_virtual.expire_env_days`) never drops `base_environment` or an environment listed in `env_schemas`. With `physical_schemas_by_location` an environment is dropped only when it is idle in every location that has it, so the `virtual_gc` macro refuses it together with `location`.

---

### `dbt-virtual adopt`
Zero-compute migration of an existing deployment: runs `dbt compile`, computes fingerprints, and for every virtual `table` / `incremental` model clones `<env_schema>.<model>` into `<physical_schema>.<model>__<fp>`, replaces the table with a view (unless `--keep-existing-table`), and registers it. Routines are not adopted; the first `build` + `promote` registers them. See [Migrating an Existing Project](migrating_existing_project.md).

```bash
dbt-virtual adopt --env prod --release v_initial_adopt [--keep-existing-table] [--skip-compile] [--known-schema <schema>]
```

---

## 2. Direct `dbt run-operation` Macros

Every lifecycle operation can also be called directly via `dbt run-operation` without the Python CLI:

```bash
# Promote (the macro audits and takes the lock only when asked: audit: true, lock: true, lock_owner: <name>)
dbt run-operation virtual_promote --args '{from_env: staging, to_env: prod, release_id: v1, audit: true, lock: true}'

# Audit
dbt run-operation virtual_audit --args '{from_env: staging, to_env: prod, release_id: v1, max_row_drop_pct: 10.0}'

# Row-level data diff (logs DBT_VIRTUAL_DIFF_JSON:{...}; fails above max_mismatch_pct)
dbt run-operation virtual_data_diff --args '{from_env: staging, to_env: prod, models: [orders], threshold: 10000, max_mismatch_pct: 2.0}'

# Rollback
dbt run-operation virtual_rollback --args '{env: prod, to_release: v0}'

# Acquire & Release Concurrency Lock
dbt run-operation virtual_acquire_lock --args '{env: prod, owner: ci_run_99, ttl_minutes: 30}'
dbt run-operation virtual_release_lock --args '{env: prod, owner: ci_run_99}'

# Remove the table leases of a killed build (only when no build of that environment is running)
dbt run-operation virtual_release_build_leases --args '{env: pr_42}'

# Init & Drop Ephemeral Environment
dbt run-operation virtual_init_env --args '{env: pr_42, from_env: prod}'
dbt run-operation virtual_drop_env --args '{env: pr_42}'

# Garbage Collection
dbt run-operation virtual_gc --args '{dry_run: true, retention_releases: 5, retention_days: 7}'

# Export state (prints a DBT_VIRTUAL_STATE_JSON:{...} log line)
dbt run-operation virtual_export_state --args '{env: staging, base_env: prod}'
```

A plain `dbt build` needs no step before it: the package's `on-run-start` hook leases and clones the base tables of new incremental models. The step after it is a macro. When you call it yourself, pass the same `--target` and `--vars` as the `dbt build` it belongs to:

```bash
# After dbt build: complete the release with the environment's unchanged objects
dbt run-operation virtual_snapshot_release --target staging \
  --args '{env: staging, release_id: v1, models_json: {orders_metrics: {materialized: incremental}}}' --vars "$VARS"
```

## Upgrading from 0.1.0

Switch `packages.yml` to the new version, run `dbt deps`, and use the CLI as before. Verified by
`tests/test_dbt_duckdb_upgrade_v010.py` (real dbt on DuckDB) and `scripts/run_emulator_concurrency_upgrade_e2e.py`
(BigQuery emulator), which build and promote with the `v0.1.0` tag and then continue with the current code.

- **The registry migrates itself.** A 0.1.0 registry has no `schema_key`, `build_quality` or `sealed_at`.
  `status`, `build`, `promote`, `rollback` and `drop-env` add them with `ADD COLUMN IF NOT EXISTS` the
  first time they touch the registry (`migrate_registry_if_old`). Releases written by 0.1.0 stay readable
  and `rollback --to-release <old release>` works. They carry no seal, so `--require-sealed` refuses them
  until you run `virtual_seal_release` for the release.
- **Fingerprints changed since 0.1.0** (they no longer depend on the target's datasets), so the first
  `dbt-virtual build` after the upgrade names new physical tables (the test rebuilt both `table` models).
  To keep a 0.1.0 table instead, set `physical_version` on the model to its current fingerprint
  (`dbt-virtual status` shows it); the build then reuses it with no compute and creates no table.
  For the same reason `dbt-virtual promote` refuses to re-promote a release built by 0.1.0 (its
  fingerprints differ from the current code's); not measured: `incremental` models across the upgrade.
