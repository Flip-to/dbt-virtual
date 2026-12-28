# Is dbt-virtual ready for a CI-only use?

Dated `docs/findings/20261228_ci_only_readiness_review.md`.

## Question

A downstream project wants dbt-virtual in CI only, for table and incremental models, with production and the
nightly run untouched. Is the package well tested, BigQuery first? Does it follow that project's development
rules, tech debt included? Do the paths a CI-only use needs work?

CI-only is the first stage. The goal is a persistent `staging` environment built from `master`, with PR environments
started from it, and later, optionally, promotion to production. Section 4 looks at those two stages.

## Method

Commit under review: `b17e1b2` (`origin/main`, 0.2.3), 2026-12-28, Windows 11, Python 3.13 (emulator runs: 3.12).
Rules compared: the downstream project's, on the same day. No package code was changed.

- The full test suite and lint, run locally in parallel parts.
- The emulator scripts and the real dbt-bigquery tests, on `Flip-to/bigquery-emulator` commit `241b0fc` built from
  source (one container per run).
- Throwaway probes with real dbt (DuckDB, and BigQuery emulator where the SQL differs). They are not committed;
  each result below gives the setup needed to repeat it.
- Mutations: one line broken at a time in a scratch copy, then the BigQuery-dialect and unit tests run on it.

## Results

### 1. Tests and gates

| Check | Result (2026-12-28) |
|---|---|
| `ruff check src tests scripts` | pass |
| `scripts/check_docs_layout.py` | pass |
| Unit, macro and CLI tests | 268 passed, 5 skipped (the emulator tests, which need `DBT_VIRTUAL_BQ_EMULATOR`; run separately below) |
| Real dbt-duckdb projects | 66 passed |
| Upgrade from v0.1.0, `dbt parse` on BigQuery and Snowflake profiles | 8 passed |
| `scripts/run_emulator_e2e.py` | all checks passed |
| `scripts/run_emulator_concurrency_upgrade_e2e.py` | all checks passed |
| Real dbt-bigquery on the emulator (5 tests) | 5 passed |

No test failed. The suite is slow: the unit part took 36 minutes and the DuckDB part 23 on this machine, with other
work running on it.

Not run here:

- Snowflake emulator and Postgres E2E. Last green in CI run 43039805711 (2026-11-11), the last CI run on `main`.
- `scripts/run_bigquery_sandbox_e2e.py` (writes to a real GCP project). Last recorded run: 2026-11-05, so
  releases 0.2.1 to 0.2.3 have none. Nothing in this review ran on real BigQuery.

### 2. Coverage, BigQuery first

Real dbt-bigquery on the emulator (`tests/test_dbt_bigquery_emulator_e2e.py`, 5 tests) runs `plan`, `build`
(with `--release`, `--state-file`, `--select <name>`), `promote`, `status`, `audit`, `rollback`, `init-env`,
`drop-env`, `gc --dry-run`, `diff-data`, `run` and `adopt`. `gc` that really drops tables runs on the emulator
through the macro harness only (`scripts/run_emulator_e2e.py`, steps 18 and 24).

What no BigQuery run covers (searched in those files, 2026-12-28):

| Path | Best test today |
|---|---|
| `build --defer --state` | argument text with a mocked dbt (`tests/test_cli_and_macros.py:773-794`) |
| `--select state:modified+` | none |
| `dbt-virtual dbt <args>` (what the downstream draft uses) | real dbt on DuckDB (`tests/test_dbt_passthrough.py`) |
| `--vars` with a date window | DuckDB and SQL text |
| `diff`, `require_cli_fingerprints`, `--full-refresh` | DuckDB or SQL text |
| two builds of one physical table at once | none on any adapter |
| more than one dbt thread | none on BigQuery (`threads: 1` in `tests/bq_emulator_project.py`) |
| `virtual_database_name` | no test names it on any adapter |

A search by name undercounts helpers that run through their callers, so only public entry points are listed.

Are the tests real gates? Each row breaks one line and runs 14 unit and macro test files:

| Broken on purpose | Caught by |
|---|---|
| nothing (baseline) | 205 passed |
| partial tables become reusable | 2 tests in `test_promote_guards.py` |
| unregistered tables become reusable | `test_unregistered_physical_table_is_rebuilt_not_reused` |
| `--select` ignored by `build` | 2 tests in `test_pilot_fixes_bigquery.py` |
| `--defer` / `--state` not passed | 1 test, argument text only |
| `DBT_EMPTY` kept for the compile | `test_compile_runs_without_dbt_empty_and_other_commands_keep_it` |
| every model counts as virtual (CLI) | 10 tests |
| SQL comments change the fingerprint | 1 test in `test_fingerprint.py` |
| `partial_build_vars` ignored | `test_sync_env_view_marks_windowed_builds_partial` |
| `--empty` not marked partial | `test_sync_env_view_marks_empty_and_explicit_partial_builds` |
| BigQuery lock steals a live lease | `test_merge_adapters_acquire_with_one_merge` |
| `drop-env` ignores protected schemas | `test_drop_env_refuses_schemas_of_other_environments` |
| `drop-env` leaves its pointers | `test_virtual_promote_rollback_init_drop_and_gc_operations` |
| leftover clone not re-seeded | `test_a_genuine_orphan_is_still_reseeded` |
| BigQuery `gc` drops protected tables | not by these tests; caught by `run_emulator_e2e.py` step 18 |
| BigQuery `gc` ignores `--retention-days` | **nothing**: these tests and the whole emulator script stay green |

The last row matters for a shared dataset: that age limit is what keeps `gc` away from a table another build has
just created and not registered yet (`ci_paths_untested_on_bigquery`).

### 3. The paths a CI-only use depends on

Every probe ran on 2026-12-28 with real dbt.

| # | Path | Result | Where it ran | Debt file |
|---|---|---|---|---|
| 1 | Turn the package on for one target only | Works: `+virtual_env: "{{ target.name == 'staging' }}"` gave `True` and a `up__<fp>` name on `staging`, `False` and the plain name on `prod` | DuckDB (parse) | |
| 2 | Tables and incrementals only | No setting; views and routines follow the same flag. `dbt-virtual build` then skips plain views: `--select "up v"` exits 0 without creating `v` | DuckDB | `virtual_gate_not_per_materialization` |
| 3 | `build --select state:modified+ --defer --state` | Fails: `Got a state selector method, but no comparison manifest`. Works with `DBT_STATE` set. No `--exclude` flag | DuckDB, BigQuery emulator (the `DBT_STATE` case: DuckDB) | `build_select_ignores_state_and_defer` |
| 4 | `build --select <name> --defer --state`, parent built by nobody | Works | DuckDB, BigQuery emulator | |
| 5 | The same after another PR built the parent in a shared `physical_schema` | Fails: the env view of the parent does not exist. Works with `--state-file` | DuckDB | `defer_blocked_by_other_env_table` |
| 6 | Two PRs building the same new incremental at once, shared `physical_schema` | The second build drops and rebuilds the first one's table while the first still runs; both exit 0 | BigQuery emulator (and DuckDB) | `concurrent_builds_share_unregistered_tables` |
| 7 | REUSE across runs | Works between environments, with a `--state-file` and an unchanged fingerprint. Never with the passthrough | DuckDB; `test_build_select_never_rebuilds_a_reuse_table` on the emulator | |
| 8 | Fingerprints with CI date vars | A new `backfill_end` changes the model and its children. Vars holding today's date change every day | DuckDB | `window_vars_change_fingerprints` |
| 9 | Windowed tables listed in `partial_build_vars` | Marked `partial` and never reused, by design (`planner.py:199-200`) | mutation check above | `window_vars_change_fingerprints` |
| 10 | `drop-env` then `gc`, built without `--release` | Table dropped | BigQuery emulator | |
| 11 | `drop-env` then `gc`, built with `--release` (the pattern in `docs/guides/ci_cd_workflows.md`) | Table stays: the dropped environment's candidate release still protects it | BigQuery emulator | `drop_env_keeps_candidate_releases` |
| 12 | `build --select i1` with another changed incremental `i2` | `i2` is cloned too and left unregistered. Needs a base environment, so it does not affect a CI-only use | DuckDB | none; noted here |

How the downstream draft fits: it sets `physical_schema` to the PR's own dataset and calls
`dbt-virtual dbt --env ci build`. That avoids the shared-table
problems (rows 5, 6 and 11), and gives no REUSE at all: the passthrough never plans
(`src/dbt_virtual/cli.py`, `cmd_dbt_passthrough`) and the PR's dataset is recreated on each run. REUSE
is what would save compute in CI, so the choice between the two designs decides which gaps matter.

`SEED_INCREMENTAL` never applies in a CI-only use: it clones from the base environment's registry, and production
would have none. Is there still a benefit over plain Slim CI without REUSE? Not measured; compare bytes billed for
the same PR both ways before adopting.

### 4. The next stages: a persistent staging, then promotion to prod

These come after the CI-only paths. Every row ran on 2026-12-28 with real dbt-bigquery on the emulator (commit
241b0fc), with `base_environment: staging`, one shared `physical_schema`, one dbt thread and a PR environment that is
not listed in `env_schemas`. No test in the repo builds or starts anything from a base other than `prod`.

| # | Path | Result | Debt file |
|---|---|---|---|
| S1 | `init-env --env pr_a --from staging` | Works: the PR reads staging's rows, nothing is built | |
| S2 | PR changes an incremental, `status --base-env staging`, `build --state-file` | Works: `SEED_INCREMENTAL`, `CLONE` from staging's table, history kept, the unchanged table is REUSE, staging unchanged | |
| S3 | The same with `status` and no `--base-env` | The plan says `FULL_BUILD`: the default base is the literal `prod` | `cli_defaults_assume_prod_base` |
| S4 | After the merge, `plan --env staging` | REUSE of the table the PR built. Staging then serves what the PR loaded, until its next refresh | |
| S5 | `drop-env` of the PR | Works: staging's data stays | |
| S6 | `build --env staging` again with no code change | Loads nothing (REUSE). The daily refresh is `run --env staging` | |
| S7 | `run --env staging` | Works, in place: a PR environment that shares the table sees the new rows at once | |
| S8 | `run` with `--vars` | Exits 2: the flag does not exist | `cli_defaults_assume_prod_base` |
| S9 | Staging built over a date window (`partial_build_vars`), then `init-env` | Refused: `built partially (windowed ...)`. The PR's plan is `FULL_BUILD` for every table, the unchanged one included | |
| S10 | Later stage: `promote --from staging --to prod` | Works, without an audit: auditing is on by default only for `base_environment` | `prod_unguarded_when_base_is_not_prod` |
| S11 | Later stage: `drop-env --env prod` | **Not refused**: prod's dataset of views is dropped | `prod_unguarded_when_base_is_not_prod` |

S9 is by design (`docs/decisions/20261104_promotion_guards.md`), and it rules out a staging that is rebuilt every
night over the last N days, which is one of the designs considered downstream. Such a staging can be neither a clone
source nor a REUSE source. PR environments that start from staging need its tables complete.

Staging needs one `physical_schema` shared with the PR environments: that is how REUSE and `CLONE` reach its tables.
So the design that avoids rows 5, 6 and 11 above ends with stage 1, and their fixes come before staging.

`promote`, `audit` and `rollback` with `base_environment: prod` run on the emulator with real dbt
(`tests/test_dbt_bigquery_emulator_e2e.py:71-139`), and the mutations above show their guards are tested. Rollback with
`base_environment: staging`, a refresh of staging while a PR builds, and any of this on real BigQuery: not measured.

### 5. Tech debt

- Five of the six open items are still true at `b17e1b2` (read from the code). All six have their
  `TECH_DEBT(<slug>)` marker (`bare_dbt_run_...` at
  `hooks.sql:60,117` and `virtual_routing.sql:48`; `cli_lock_owner_...` at `cli.py:143`; `companion_state_gaps` at
  `companion_state.sql:3`; `registry_delete_insert_...` at `operations.sql:40`; `reuse_pointer_...` at
  `guards.sql:32`; `snowflake_lock_...` at `dispatch.sql:598` and `operations.sql:103`).
- `reuse_pointer_build_quality`: the reported symptom did not appear. In a `DBT_EMPTY=true` build next to a REUSE
  table, the reused release row was `full` and its pointer NULL. The file has the probe and what stays open.
- The two paid items cite a commit (`paid_by: 5390909`); the convention asks for `Flip-to/dbt-virtual#N`.
- Gaps with no file until now, added by this review: `concurrent_builds_share_unregistered_tables`,
  `build_select_ignores_state_and_defer`, `defer_blocked_by_other_env_table`,
  `drop_env_keeps_candidate_releases`, `virtual_gate_not_per_materialization`, `window_vars_change_fingerprints`,
  `gc_expire_env_days_ignored_multi_location`, `diff_data_needs_dbt_on_path`, `ci_paths_untested_on_bigquery`,
  `prod_unguarded_when_base_is_not_prod`, `cli_defaults_assume_prod_base`. Their code markers are pending: this
  review changed no package code. `scripts/check_docs_layout.py` checks that a marker has a file, not that an
  open file has a marker, so it does not report this.

### 6. Rules

The style matches the downstream project's: snake_case names, frontmatter, generated indexes, decision and debt files
with markers. What this repo writes down and does not do, or lacks:

| Topic | Here (`b17e1b2`) |
|---|---|
| Evidence rule | 4 short rules, with no table of which evidence fits which claim |
| Proof levels L0 to L4 | `a2v-track.md` points to `docs_and_specs.md`, which names them and does not define them |
| A2V | no check that the proof is newer than the last code commit |
| Beans | "completed + archived" is written, but no bean is archived; 9 beans are still `in-progress` with their PRs merged (0024, 0027 to 0033, 0039) |
| Review | every merged PR has zero GitHub reviews; the `Reviewed` row names the agent that built the change |
| Docs guard | does not look for markers in `.github/` or `dbt_project.yml` |
| Folders | `CLAUDE.md` lists `runbooks/`, which does not exist |

## Conclusion

The package is well tested for what it was built for, the release lifecycle, and most tests are real gates. It is
not ready for the CI-only use as described: the paths that use needs have no BigQuery test, and probing them found
failures while every test is green. The rules are followed in form; the main differences are the missing outside
review and stale beans.

It can be tried safely today only with one `physical_schema` per PR, as the downstream draft does. That design gives no
REUSE, so its saving over plain Slim CI is an open question. A shared `physical_schema` should wait for item 1.

What to fix first:

1. `concurrent_builds_share_unregistered_tables` (high, m): one PR deletes a table another PR is using, and both
   jobs are green.
2. `defer_blocked_by_other_env_table` (medium, m): a PR fails or passes depending on what other PRs built.
3. `build_select_ignores_state_and_defer` (medium, s): without it Slim CI cannot use the command that does REUSE.
4. `window_vars_change_fingerprints` (medium, m): decides whether REUSE ever happens in CI. A pinned window per PR
   is a workaround with no package change.
5. `virtual_gate_not_per_materialization` (medium, s): the "tables and incrementals only" switch.
6. `drop_env_keeps_candidate_releases` (medium, s): storage of closed PRs is never freed when built with `--release`.
7. `ci_paths_untested_on_bigquery` (medium, m): paid in part by the tests of items 1 to 6; add the `gc` age test.
8. Process: a review by someone other than the author, the nine stale beans, L0 to L4
   definitions.
9. `gc_expire_env_days_ignored_multi_location`, `diff_data_needs_dbt_on_path` (low, s).

Before the staging stage, after the list above:

10. `prod_unguarded_when_base_is_not_prod` (high, s): must land before `base_environment` is set to `staging`.
11. `cli_defaults_assume_prod_base` (medium, s).
12. Decide downstream whether staging is windowed or complete (row S9), and say in the CI guide that a windowed
    staging cannot be a base environment.
13. Emulator tests that start from `base_environment: staging`: seed, REUSE, `run`, `init-env`, `drop-env`.

If each PR keeps its own `physical_schema`, items 1, 2 and 6 stop mattering, and 3 and 5 come first. That holds
for stage 1 only: staging shares one `physical_schema`, so they return.
