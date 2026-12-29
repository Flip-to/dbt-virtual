# dbt-virtual against SQLMesh and dbt State

Dated `docs/findings/20261229_sqlmesh_and_dbt_state_comparison.md`.

## Question

What do SQLMesh and dbt State do that dbt-virtual does not, and in which order should the gaps be closed?

## Method

Read on 2026-12-29. Nothing of SQLMesh or dbt State was run, and no account was created.

- **dbt-virtual**: `main` at `0e65348`.
- **SQLMesh**: source of `TobikoData/sqlmesh` at commit `628e3b21bc` (Apache-2.0). Paths below are under `sqlmesh/`.
- **dbt State**: the public documentation, and the client package `dbt-state` 2.71.1 from PyPI (Apache-2.0),
  unzipped and read, not installed. Its decision service is closed.

Most of the SQLMesh and dbt State reading was done by two research agents; the clone condition and the compiled SQL
submission were read again by the author. In the PR's review a third reader checked the claims against the sources again
(its corrections are in the text), except those about the dbt State client package, which rest on one reading. The interval model and the price of dbt State are in
`docs/specs/20261229_interval_tracking.md` ([PR 52](https://github.com/Flip-to/dbt-virtual/pull/52)) and are not
repeated here.

## Results

### Area by area

| Area | SQLMesh | dbt State | dbt-virtual |
|---|---|---|---|
| Change detection | Data and metadata hashes of the model and its parents, macro definitions included (`core/snapshot/definition.py:117-137`, `core/model/definition.py:1131-1280`, `:1631`). A change is metadata only when the rendered queries are equal (`:1091`, `:1594`) | Hash of the parsed rendered SQL, ignoring whitespace and aliases ([FAQ](https://docs.getdbt.com/faqs/State/model-change-calculation)) and comments ([about](https://docs.getdbt.com/docs/deploy/dbt-state-about)), plus data freshness ([`lag_tolerance`](https://docs.getdbt.com/reference/resource-configs/lag-tolerance)) | Merkle hash of compiled SQL (canonicalized) and raw SQL (normalized as text: comments, whitespace and names that vary by target; no AST), and config (`src/dbt_virtual/fingerprint.py`) |
| Breaking vs non-breaking | Added projections are non-breaking; children of such a change keep their tables (`core/model/definition.py:1569`, `core/snapshot/definition.py:1122-1165`). Child of a breaking parent is breaking whatever columns it reads (`core/plan/builder.py:750-795`) | Not documented. The client has an off-by-default `compare_selected_columns` (`config.py:236`) | `diff` classifies columns (`planner.py`), and only `diff --fail-on-breaking` acts on it (exit code 2): `plan` and `build` give every virtual descendant of a changed model a new version, unless it pins `physical_version` |
| Reuse and clone | One table per version. A clone only for forward-only dev previews (`core/snapshot/evaluator.py:1600-1613`) | Skip in place, or clone from any environment ([about](https://docs.getdbt.com/docs/deploy/dbt-state-about)) | Same table behind a view; a new incremental version is cloned from the base and runs its delta (`SEED_INCREMENTAL`) when the base has a complete table with the same partitioning and clustering and the run is no `--full-refresh`, which in SQLMesh's terms is forward-only |
| Environments | Views over versioned tables, one week TTL, janitor (`core/constants.py:20-22`, `core/janitor.py`) | dbt targets and schemas; no views or lifecycle documented | Views, `init-env`, `drop-env`, `gc`, `expire_env_days` |
| Intervals and backfill | Per version, gaps, lookback, batches, restatement, preview-only kinds (batches `core/scheduler.py:339`, restatement and previews `core/plan/builder.py:396`, gaps `core/state_sync/db/facade.py:583`; no line noted for lookback) | Not documented | `_intervals` is written and never read (spec, Problem 4) |
| Promotion | Refuses gaps and a plan made against another state (`core/state_sync/db/facade.py:147-245`, `:583`). Views swap one by one | No promotion step documented | View swap, lease lock, fingerprint, quality and seal guards, row count and partition audit |
| Rollback | No environment rollback command found; `sqlmesh rollback` reverts a state migration (`cli/main.py:1051`). Revert the code and plan again: a virtual update with no rebuild while the old table was not collected, except after forward-only changes (`docs/concepts/plans.md:78-102`, `:332`, from the repository's root) | Not documented | `rollback` repoints views and redeploys routines |
| Incremental kinds | Time range, unique key, partition, SCD2, unmanaged, custom (`core/model/kind.py:467` to `CustomKind` at `:957`) | dbt's strategies; incrementals are cloned first ([`pre_clone`](https://docs.getdbt.com/reference/resource-configs/pre-clone)) | dbt's strategies |
| Custom materializations | dbt ones run inside SQLMesh, (`core/snapshot/evaluator.py:3092-3250`), never cloned (`:1609`) | Skipped, never cloned; Python models always build ([about](https://docs.getdbt.com/docs/deploy/dbt-state-about)) | Routines are first class; a project's own routine materializations register through `register_routine_deployment`; snapshots are not virtual |
| CI flow | A bot: lint, unit tests, approvers, PR environment, plan preview, deploy, cleanup (`integrations/github/cicd/command.py:192-322`) | Plain dbt jobs with a service token ([CI/CD](https://docs.getdbt.com/docs/deploy/dbt-state-cicd)) | CLI commands; the workflow is written by the project (`docs/guides/ci_cd_workflows.md`) |
| State | A separate database is recommended over the warehouse (`docs/guides/configuration.md:955-960`, from the repository's root); BigQuery has no transactions there (`core/engine_adapter/bigquery.py:66`) | Hosted by the vendor. The BigQuery client calls `get_table` once per table (`adapters/bigquery.py`) | Tables in the warehouse. Bytes and latency on BigQuery: not measured for any of the three |

### What the dbt State client sends

This adds to the spec's build-or-buy section: the client package submits the node's compiled SQL
(`dbt_state/submitter.py:135`), and with it table names, project, profile and target names and relation names
(`dbt_state/request_builder.py:582-614`). Telemetry cannot be turned off (`dbt_state/config.py:30-31`). The
documentation says only the hash is kept. A second point for anyone trying it: writers that do not run the plugin,
such as a scheduled run elsewhere, are not described. Since outside changes to a target are ignored by default
([config](https://docs.getdbt.com/reference/resource-configs/ignore-external-modifications)), could a later clone
trust a table built by other code? Not tested.

### Gaps, in priority order

| # | Gap | Kind | State |
|---|---|---|---|
| 1 | A macro used only by an `is_incremental()` branch did not change the fingerprint: stale logic reused | correctness | [PR 53](https://github.com/Flip-to/dbt-virtual/pull/53) |
| 2 | A table built over dates in `--vars` could be promoted | safety | spec PR 1 |
| 3 | Which days a table holds: fill kinds, records, gap check, filling on promotion | feature | spec PRs 2 to 8; owner's choices A and B |
| 4 | A column added to a parent gives every virtual descendant a new version (tables rebuild, incrementals are seeded) | compute | not designed; see below |
| 5 | Changing only keyword case, a space where the other form has none (`a=1`, `a = 1`) or a Jinja comment rebuilds the model and everything below (probe of 2026-12-29 with `compute_node_fingerprint`; doubled spaces, line breaks and SQL comments do not) | compute | needs the owner: fixing it renames every table once |
| 6 | A virtual model whose compiled SQL holds a value read from the warehouse or the clock gets a new table whenever that value moves. `--explain-fingerprint` flags some of them (clock functions, full timestamp literals); how many such models a project has is not measured here | compute | not designed |
| 7 | `plan` does not say whether a model changed itself or only through a parent, nor that a seeded incremental keeps history made by the old code | review | not designed |
| 8 | Reuse never looks at new source data (dbt State does) | freshness | `run --env` is the answer for a persistent environment; document rather than build |
| 9 | No CI bot, plan comment or approval flow | ergonomics | not designed |

For gap 4, SQLMesh keeps a child's table when the parent's change only adds projections, using the previous version
from its state. dbt-virtual computes a fingerprint from the code alone, and `promote` checks it that way. Two ways
exist: record the category in the registry, or hash for each child only the parts of a parent it reads. The second
keeps fingerprints a function of the code and could be finer than SQLMesh, but a wrong rule reuses stale data
silently, so it should start opt-in, with a written design.

## Conclusion

Of the three, only dbt-virtual is documented with routines in environments and a one-command environment rollback.
SQLMesh reverts by reverting the code and planning again, and runs its audits during `plan`
(`docs/concepts/audits.md:4-13`). dbt-virtual is behind SQLMesh in knowing which days a
table holds (3) and in not rebuilding after a harmless change (4, 5), and behind dbt State in ignoring cosmetic
changes and in looking at data freshness.

Build or buy: the recommendation of the spec (keep building) is unchanged by this reading.
