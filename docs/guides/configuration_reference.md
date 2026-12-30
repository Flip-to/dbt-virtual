# Configuration & Parameters Reference

This page documents every configuration parameter supported by `dbt-virtual`, both at the **project level** (`vars.dbt_virtual` in `dbt_project.yml`) and at the **model level** (`config(...)` in SQL files or `dbt_project.yml`).

---

## 1. Complete `dbt_project.yml` Example

Here is the standard `vars.dbt_virtual` block in `dbt_project.yml`, for a project whose environments each expose their models in one schema:

```yaml
vars:
  dbt_virtual:
    enabled: true
    physical_schema: "analytics_physical"
    environment: "{{ env_var('DBT_VIRTUAL_ENV', target.name) }}"
    base_environment: "prod"
    ref_resolution: "env_view"   # Default Option A ('env_view'). Also supports 'physical', 'hybrid'
    env_schemas:
      staging: "analytics_staging"
      prod: "analytics"
    retention_releases: 5
    retention_days: 7

on-run-start:
  # Clone the base environment's table for changed incremental models BEFORE dbt materializes them.
  - "{{ dbt_virtual.seed_incremental_clones() }}"
```

A project that publishes to **several datasets** in production (for example marts in `analytics` and `analytics_gold`, table functions in a dataset that applications query) maps each environment to a set of schemas instead; see [`env_schemas`](#env_schemas) below for the full BigQuery example.

Always set the keys you rely on: `vars` are not deep-merged, so a `vars.dbt_virtual` block in your project replaces the package's own block as a whole, and any key you leave out takes the built-in default listed below (`macros/fingerprint/get_fingerprint.sql`, `get_config`).

---

## 2. Project-Level Parameters (`vars.dbt_virtual`) Explained

### `enabled`
- **Type**: `boolean`
- **Default**: `true`
- **What it does**:
  Master kill-switch for `dbt-virtual`. When set to `true`, models with `virtual_env: true` are routed to `physical_schema` with content-addressed `<model>__<fp>` aliases and managed via virtual views.
- **When to change it**:
  Set `enabled: false` if you ever want to temporarily bypass virtual environments and run standard in-place dbt builds. Because `--vars` replaces the whole `dbt_virtual` mapping, pass the complete block with `enabled: false`, or set it in `dbt_project.yml`.

---

### `physical_schema`
- **Type**: `string`
- **Default when omitted**: `"dbt_virtual_physical"` (every example in these guides sets `"analytics_physical"`)
- **What it does**:
  Defines the one shared warehouse dataset/schema where:
  1. **Immutable physical tables** of every `table` / `incremental` virtual model are materialized (`analytics_physical.<model>__<fingerprint>`), whatever the model's custom schema and whatever environment built it.
  2. **State registry tables** are stored:
     - `analytics_physical._environments` (active model/routine pointers per environment, with the object's custom schema in `schema_key`)
     - `analytics_physical._releases` (immutable release history and routine DDL templates for promotion & rollback)
     - `analytics_physical._locks` (TTL-based concurrency leases: one row per environment being promoted, one `table:<physical table>` row per incremental table a build is creating, and one `created:<physical table>` row per `partial` table that had disappeared and that a run without a window is building again; the run deletes its own rows when it ends)
     - `analytics_physical._intervals` (days held by tracked `interval` tables, and the `--start` / `--end` notes of other models)
  The registry is created the first time it is needed. A registry created before `schema_key` existed gets the column added (`ALTER TABLE ... ADD COLUMN IF NOT EXISTS schema_key`) on the next run; rows without it mean "the environment's default schema".
- **Best Practice**:
  Grant write permissions on `analytics_physical` to your CI/CD service account, while BI tools (Looker, Tableau, Metabase, Hex) and end users only query the environment schemas (`analytics`, `analytics_staging`, ...). `dbt-virtual drop-env` refuses to drop this schema.

---

### `physical_schemas_by_location` (multi-region BigQuery)
- **Type**: `dict[string, string]` (location to physical schema)
- **Default when omitted**: `{}` (one physical schema, one registry)
- **Example**:
  ```yaml
  vars:
    dbt_virtual:
      physical_schema: "rt_virtual_physical"            # default and EU
      physical_schemas_by_location:
        EU: "rt_virtual_physical"
        US: "rt_virtual_physical_us"
      schema_locations:                                  # optional: enables the mismatch check
        rt: EU
        rt_staging: EU
        rt_us: US
        rt_staging_us: US
      env_schemas:
        prod:    {default: "rt",         us: "rt_us"}
        staging: {default: "rt_staging", us: "rt_staging_us"}
  models:
    my_project:
      +virtual_env: true
      us_marts:
        +schema: us
        +virtual_location: US
  ```
- **What it does**:
  A BigQuery view cannot read a table in another location, `CLONE` needs the same location and a job runs in one location, so each location gets its own physical schema and its own registry (`_environments`, `_releases`, `_intervals`, `_locks`). A model's location is `+virtual_location` (or `meta.virtual_location`), else the profile's `location`. `physical_schema` is the schema for every location not listed and is iterated as a registry only when you set it yourself. A location with no entry and no `physical_schema`, or a model with no location, is a compiler error.
  - **Routing**: physical tables go to their location's schema. Environment views and routines go to the environment dataset of the model's custom schema: map the custom schema of US models (`schema: us`) to a US dataset in `env_schemas`, as above.
  - **Validation**: with `schema_locations` (dataset to location), parsing fails when a virtual model's physical dataset or the dataset of any environment in `env_schemas` is declared in another location than the model. Datasets you do not declare are not checked. With `schema_locations` set, an unmapped environment such as `pr_42` gets one schema per base schema (`rt_pr_42`, `rt_us_pr_42`).
  - **Operations**: `promote`, `rollback`, `audit`, `gc`, `drop-env`, locks and `status` run once per location (one job per location); promote and rollback fail only when no location has the release. `promote` locks and checks every location before it changes the first one. The `location` argument of the macros (`dbt run-operation virtual_promote --args '{..., location: US}'`) limits an operation to one location (`default` stands for `physical_schema`).
  - **Datasets** the package creates are created with `OPTIONS (location = ...)`.
  - **Jobs**: a dbt BigQuery connection has one job location. Leave `location` unset in the profile so BigQuery infers it from the dataset in each statement, or build each location with its own target and `--select`. Not verified on real BigQuery (see decision [`20261105_physical_location_per_region`](../decisions/20261105_physical_location_per_region.md)).

---

### `environment`
- **Type**: `string` (may contain Jinja)
- **Default when omitted**: `target.name`
- **What it does**:
  Identifies the logical virtual environment currently being built or queried (for example: `staging`, `prod`, `pr_42`, `dev_alice`). It decides which `env_schemas` entry views and routines are written to and under which environment their pointers are recorded in `_environments`.
- **Precedence**: `dbt-virtual build --env <name>` passes `--vars '{_dbt_virtual_env: <name>}'`, which wins over this setting (`get_current_env`). The setting matters for bare `dbt run` / `dbt build` and for `on-run-start` hooks.
- **Jinja is rendered**: dbt only renders a `var` whose whole value is a string, so Jinja nested inside the `dbt_virtual` mapping arrives unrendered; `dbt-virtual` renders every string value itself. Covered by `tests/test_dbt_duckdb_regressions.py::test_bare_dbt_run_renders_nested_config_and_registers_physical_fingerprint` (with `"{{ var('_dbt_virtual_env', target.name) }}"`).
- **Mapping several dbt targets to one environment**: if production runs under several profile targets (a scheduler service account, a backfill target, ...), map all of them to `prod` so they update the same environment:
  ```yaml
  vars:
    dbt_virtual:
      environment: "{{ 'prod' if target.name in ['prod', 'prod_scheduler', 'prod_backfill'] else env_var('DBT_VIRTUAL_ENV', target.name) }}"
  ```
- **Ephemeral environments**: with `environment: "{{ env_var('DBT_VIRTUAL_ENV', target.name) }}"`, `DBT_VIRTUAL_ENV=pr_123 dbt build --target staging` builds into the `pr_123` environment without a new profile target. `dbt-virtual build --env pr_123` instead passes `--target pr_123` to dbt, so it needs an output named `pr_123` in `profiles.yml` (see [CLI reference](cli_and_operations.md)). Prefer `dbt-virtual build`: a bare `dbt build` cannot include upstream fingerprints in physical table names ([tech debt](../tech_debt/bare_dbt_run_parse_time_fingerprint.md)).

---

### `base_environment`
- **Type**: `string`
- **Default**: `"prod"`
- **What it does**:
  Names the environment new ones start from: production, or a persistent staging that PR environments branch off. It serves five purposes:
  1. **Incremental Clone Source (`seed_incremental_clones`)**: When a model's SQL changes in `staging` or `pr_123`, `seed_incremental_clones()` (run by `dbt-virtual build` and by the `on-run-start` hook, before dbt materializes anything) looks up the active physical table for `base_environment` (`prod`) in `_environments` and clones it (`CREATE TABLE new_fp CLONE prod_fp`) so your incremental model starts with full production history.
  2. **Planner Baseline (`dbt-virtual plan`)**: `base_env_state` in the state file (`dbt-virtual status --base-env prod --output state.json`) decides whether a modified incremental model is `SEED_INCREMENTAL` (base table exists) or `FULL_BUILD`.
  3. **Schema of unmapped environments**: an environment not listed in `env_schemas` gets `<base_environment default schema>_<env>` (see below).
  4. **Teardown Guardrail (`virtual_drop_env`)**: `dbt-virtual drop-env` refuses to drop `base_environment`, an environment listed in `env_schemas` (unless `--allow-listed`), `physical_schema`, or any schema that belongs to another environment listed in `env_schemas`. `init-env` refuses to repoint `base_environment` or a listed environment that already has objects.
  5. **CLI defaults**: `init-env --from` and `status --base-env` default to it, and `dbt-virtual promote` audits by default when it is the target.

---

### `virtual_materializations`
- **Type**: `list` of materialization names, no Jinja
- **Default**: unset (every node with `virtual_env: true` is virtualized)
- **What it does**:
  Limits virtualization to the listed materializations, so a folder or project can carry `+virtual_env: true` while, for example, its views and routines deploy as usual:
  ```yaml
  vars:
    dbt_virtual:
      virtual_materializations: ["table", "incremental"]
  ```
  The macros (`is_virtual_node`) and the CLI read the same var. The CLI reads it from `--vars` or from the top-level `vars.dbt_virtual` of `dbt_project.yml`, not from a project-scoped `vars.<project>.dbt_virtual`. Anything but a list of literal names fails.

  Limiting the list after releases exist leaves the excluded objects to dbt: `promote` and `rollback` neither deploy nor drop them, and forget their environment pointers, except that of a table whose environment object is still the view, which keeps `gc` off the physical table it reads. The check is only that the object is a view, so a model changed to a `view` keeps its old table protected too.

---

### `ref_resolution`
- **Type**: `string` (`"env_view"` | `"physical"` | `"hybrid"`)
- **Default**: `"env_view"`
- **What it does**:
  Controls how `{{ ref('upstream_model') }}` resolves when compiling a downstream model (requires the `ref()` override shown in [Getting Started](getting_started.md)).

| Mode | How `{{ ref('orders') }}` Compiles | Best For |
|---|---|---|
| **`"env_view"`** *(Default, Option A)* | `analytics_staging.orders` (the virtual environment view, in the schema of `orders`' custom schema) | **Recommended for almost all projects**, especially BigQuery projects with Table Functions (`TVF`), views, or external BI queries. When `orders` is promoted or updated, downstream views and TVFs automatically read the new table through the environment view without needing to be recompiled. |
| **`"physical"`** *(Option B)* | `analytics_physical.orders__58cce796d2a1` (the exact physical table) | Pure table/incremental pipelines with no TVFs where you want every compiled table query pinned directly to its upstream physical table identifier at compile time. |
| **`"hybrid"`** *(Option C)* | Routes routine/view callers (`table_function`, `virtual_function`, `function`, `procedure`, `view`) to `analytics_staging.orders`, and table/incremental callers to `analytics_physical.orders__58cce796d2a1` | Projects that mix incremental tables with BigQuery TVFs and want direct physical table reads during incremental builds while keeping TVFs bound to stable environment view names. |

With `--defer`, a parent that is not selected can resolve to the shared physical table or to the relation the `--state` manifest names, in every mode (see [the decision](../decisions/20261228_deferred_parents_read_from_finished_tables.md)).

`"explicit"` (the former Option D) and unknown values are rejected with a compile error; `"explicit"` used to behave exactly like `"physical"` (see [the decision](../decisions/20261105_ref_resolution_explicit_is_rejected.md)).

---

### `env_schemas`
- **Type**: `dict[string, string | dict[string, string]]`
- **Default when omitted**: `{"staging": "staging", "prod": "prod"}`
- **What it does**:
  Maps each logical environment to the warehouse dataset(s)/schema(s) where its environment views and routines (`table_function`, `virtual_function`, `procedure`) are created. Physical tables never go here; they always go to `physical_schema`.

Each environment entry takes one of two forms:

| Form | Example | Where an object with `config(schema='<c>')` lands |
|---|---|---|
| **String** | `staging: "analytics_staging"` | Always in that one schema, whatever `<c>` is (every custom schema collapses into it). |
| **Mapping** | `prod: {default: "analytics", spacetime: "spacetime"}` | Models without a custom schema go to `default`. A listed custom schema goes to its own entry. An unlisted custom schema `<c>` goes to `<default>_<c>`, the rule of dbt's default `generate_schema_name`. If `default` is missing, `target.schema` is used. |

**Multi-dataset BigQuery example.** Production keeps the datasets consumers already query; staging and dev use one dataset each:

```yaml
vars:
  dbt_virtual:
    physical_schema: "analytics_physical"
    environment: "{{ 'prod' if target.name in ['prod', 'prod_scheduler'] else env_var('DBT_VIRTUAL_ENV', target.name) }}"
    base_environment: "prod"
    env_schemas:
      prod:
        default: "analytics"        # models without config(schema=...)
        spacetime: "spacetime"      # config(schema='spacetime'): table functions applications call
        # config(schema='gold') is not listed, so it becomes "analytics_gold"
      staging: "analytics_staging"  # one dataset for everything
```

With models `daily` (table, no custom schema), `orders` (table, `schema='gold'`) and `tvf_bookings` (`table_function`, `schema='spacetime'`):

| Object | `prod` | `staging` | `pr_42` (not listed) |
|---|---|---|---|
| `daily` env view | `analytics.daily` | `analytics_staging.daily` | `analytics_pr_42.daily` |
| `orders` env view | `analytics_gold.orders` | `analytics_staging.orders` | `analytics_pr_42.orders` |
| `tvf_bookings` | `spacetime.tvf_bookings` | `analytics_staging.tvf_bookings` | `analytics_pr_42.tvf_bookings` |
| Physical tables | `analytics_physical.daily__<fp>`, `analytics_physical.orders__<fp>` | same tables | same tables |

The same layout, run on DuckDB, is covered by `tests/test_dbt_duckdb_multi_schema.py`. When `tvf_bookings` is promoted from staging to prod, its references to `analytics_staging.orders` are rewritten to `analytics_gold.orders`, because each referenced virtual object keeps its own placeholder in the stored DDL (see [Routines](routines_and_tvf_testing.md)).

- **Automatic fallback for unlisted environments**:
  An environment that is **not** listed in `env_schemas` (for example `pr_42` or `dev_yuri`) gets **one** schema, `<base_environment default schema>_<env>`, for every custom schema:
  - `pr_42` → `"analytics_pr_42"`
  - `dev_yuri` → `"analytics_dev_yuri"`
  Characters other than letters, digits and `_` in the environment name become `_`. If `base_environment` itself is not listed, the prefix is `target.schema`. `sync_env_view` and `promote` create the schema when it does not exist, so ephemeral PR environments need no `dbt_project.yml` edit.
- **Changing a mapping later**: the registry stores each object's custom schema (`schema_key`), not its full location, so promote, rollback, demotion and `drop-env` always use the current mapping (decision [`20261104_per_custom_schema_env_datasets`](../decisions/20261104_per_custom_schema_env_datasets.md)).

---

### `retention_releases`
- **Type**: `integer`
- **Default**: `5`
- **What it does**:
  Used by `dbt-virtual gc` (`virtual_gc` macro). Protects all physical tables (`<model>__<fp>`) referenced by the **most recent `N` releases of each environment** in `analytics_physical._releases` (candidate, promoted and rolled-back releases), so you can always roll back at least `N` releases, however many PR releases were built meanwhile.

---

### `retention_days`
- **Type**: `integer`
- **Default**: `7`
- **What it does**:
  Used by `dbt-virtual gc` (`virtual_gc` macro). In addition to `retention_releases`, any physical table created or referenced within the last `retention_days` days is protected from garbage collection—even if it was created by an aborted or unpromoted staging/PR build.

---

### `partial_build_vars`
- **Type**: list of var names
- **Default**: `[]`
- **What it does**:
  Names of dbt vars whose presence means a windowed build (e.g. `["backfill_start", "ci_core_window_start"]`). When one is set, `sync_env_view` registers the table as `build_quality = 'partial'` and `virtual_promote` refuses it. dbt `--empty` and `_dbt_virtual_partial: true` mark a build partial without being listed. In a PR environment, `plan`, `build` and `run` make the values given in `--vars` (with them, also `--start` / `--end`) part of the physical table's name, so only builds with exactly the same window share a table; the base environment and the ones in `env_schemas` never reuse one. Do not give these vars a default in `dbt_project.yml` unless every run is a windowed one: a set var counts as partial.

---

### `complete_build_vars`
- **Type**: list of var names
- **Default**: `[]`
- **What it does**:
  A build whose `--vars` hold a value that looks like a date (`YYYY-MM-DD`, with or without a time, or `YYYYMMDD`; also inside a list or mapping) registers what it **creates** as `build_quality = 'partial'`: `table` models, new or full-refreshed incremental tables, and views and routines with a new fingerprint. A run that only adds to an incremental table an environment already points at as complete leaves it `full`, and one that only adds to a `partial` table leaves it `partial`. dbt's `--event-time-start` / `--event-time-end` and `--sample` count as dates. So do `--start` / `--end` of `dbt-virtual build` and `run`, whatever their value; with them, every view and routine the run deploys is `partial`, because its fingerprint does not hold the window.

  A run **without** a window stops at a `partial` incremental table before it touches anything, because it would only add to it: run it again with `--full-refresh --select <the models in the message>`. It does not stop, and the table stays `partial`, for a model with `full_refresh: false`, in a project with `companion_state`, or when the project has no `on-run-start` hook of the package.

  List here the vars that hold a date and are not a window (for example a run date written into an audit column). Not detected: a window given as a number (`days: 3`), by an environment variable or in `dbt_project.yml`; use `partial_build_vars` for those ([decision](../decisions/20261229_dates_in_vars_make_new_objects_partial.md)).

---

### `interval_vars`
- **Type**: mapping `{start: <var name>, end: <var name>}`
- **Default**: unset (no days are recorded)
- **Description**:
  Names the two vars that carry an `interval` model's window, and turns on the record of days in `_intervals` ([interval tracking spec](../specs/20261229_interval_tracking.md), section 2). `end` is exclusive: `start: 2026-01-01, end: 2026-01-04` is three days. Days that have not ended are never recorded. A run that creates or replaces a table with neither var set records every day from the model's `start`; a later run on that table with neither set is refused, so give the vars a default in `dbt_project.yml`. Recording needs the `on-run-end` hook (`flush_registry`). `promote` judges a tracked table by its days and not by `build_quality`: it refuses one that would become the target's table and misses days from `start` to yesterday, and lists them; one the target already uses is only warned about. A day that left the lookback counts only if it was built at least `lookback` days later, and a day stops counting when an `interval` parent builds it again. `dbt-virtual status` shows the recorded days. Below a model that dbt-virtual does not build, `interval` records nothing.

```yaml
vars:
  dbt_virtual:
    interval_vars: {start: backfill_start, end: backfill_end}
```

### `fingerprint_without_interval_vars`
- **Type**: `boolean`
- **Default**: `false`
- **Description**:
  Takes the window out of the name of `interval` models: they are hashed from their SQL compiled with two fixed dates and built with the real ones, so there is one table per code, whatever the window, and PR environments fill it together. Needs `interval_vars`. `plan`, `build`, `run`, `promote`, `adopt` and `dbt-virtual dbt` run one more `dbt compile`. Turning it on renames once every `interval` table whose SQL holds the window. Every other kind keeps its name, so an `interval` model below any model that renders the window (a view, a table) still has one table per window; so does one below an ephemeral model that renders it. Below a model that dbt-virtual does not build, the dates stay.

### `interval_writers`
- **Type**: list of environment names
- **Default**: the base environment, then the other environments of `env_schemas` in their order
- **Description**:
  An unchanged model has the same table everywhere, so filling it from a PR would change production without a promotion. A tracked `interval` table that a persistent environment uses (its pointer, or a release promoted to it) has one writer: the first environment of this list that uses it. Environments the list does not name follow in the default order. A run of another environment that would write the table stops before writing anything; leave the model out with `--exclude`. A table that only PR environments use is filled by any of them. `--full-refresh` over a window is refused for such a table, also for its writer. A project whose base is staging sets:

```yaml
vars:
  dbt_virtual:
    interval_writers: [prod, staging]
```

`dbt-virtual run --env staging` after a promotion to production stops at these tables; exclude them.

### `meta.dbt_virtual.interval` (model config)
- **Type**: `{column, start, lookback}`
- **Default**: unset
- **What it does**:
  Declares that an incremental model replaces whole days of `column` and can be completed day by day ([interval tracking spec](../specs/20261229_interval_tracking.md)). Each such table has one writer at a time (below), and `plan` shows its fill kind: `interval` (declared), `rebuild` (`table` models) or `preview_only` (every other incremental model). By declaring it you state that the model replaces whole days, that the start and end it is given alone decide which days it writes, and that it does not read its own table. `plan` refuses the declaration when it can see that it does not hold:
  - a strategy other than `insert_overwrite` (partitioned by day on `column`, without a fixed `partitions` list; not on Snowflake, where it replaces the whole table) or `delete+insert` (with `column` as the only `unique_key` and no `incremental_predicates`);
  - `this` in the model or its hooks, `partition_expiration_days`, or companion state;
  - an unknown or empty setting, or a `start` that is not `YYYY-MM-DD`.

  It does not look inside the macros the model calls. With `delete+insert`, `column` must be a `DATE`: `plan` refuses another type only when the model's `columns` declare it. Below a model or snapshot that dbt-virtual does not build, the declaration has no effect, and `plan` says so. Set it in a `.yml` file: in `config()` it is part of the raw SQL, so adding it renames the table.

```yaml
models:
  - name: daily_events
    config:
      meta:
        dbt_virtual:
          interval: {column: event_date, start: "2024-01-01", lookback: 3}
```

Every `interval` model also needs the lease check as a pre-hook; a run that selects one without it stops before building anything:

```yaml
models:
  my_project:
    daily_events:
      +pre-hook: "{{ dbt_virtual.check_run_lease() }}"
```

A run leases the table of every selected `interval` model in `on-run-start` (a row of `_locks`), and `promote` holds it from its checks until the views have moved. A second environment, or a run during a promotion, stops before it writes. A new run of the same environment takes over an earlier one, which then stops at its next model. A statement already running in the warehouse is not stopped. `build_lease_minutes: 0` and `promote --no-lock` turn this off.

- A killed run leaves its lease until `build_lease_minutes` have passed; the next run of the same environment takes it over at once. To free it for another environment sooner: `dbt run-operation virtual_release_build_leases --args '{env: pr_42, any_run: true}'`, only when no run of that environment is alive.
- A killed `promote` leaves its leases for 15 minutes, like its lock on the environment. `dbt run-operation virtual_release_lock --args '{env: prod, owner: <owner shown in the error>}'` frees both, with the part after `promote:prod:` as the owner.
- `dbt retry` works after `dbt-virtual build` and `dbt-virtual run`. After a plain `dbt build` it stops at the `interval` models: dbt tells hooks nothing about what a retry selects.
- With `promote --source-location`, the source registry is only read: a run that is writing there stops the promotion, but one that starts while the tables are being cloned is not stopped.

---

### `coverage_ignore_before`
- **Type**: date string (e.g. `"2026-01-01"`)
- **Default**: unset
- **What it does**:
  The BigQuery partition coverage audit ignores partitions older than this date (`--coverage-ignore-before` / the macro argument override it).

---

### `require_cli_fingerprints`
- **Type**: `boolean` (or a string that renders to `true` / `1` / `yes`, e.g. `"{{ env_var('DBT_VIRTUAL_STRICT', 'false') }}"`)
- **Default**: `false`
- **What it does**:
  Refuses bare dbt runs that would name virtual tables without upstream fingerprints ([tech debt](../tech_debt/bare_dbt_run_parse_time_fingerprint.md)). When `true`, a `dbt run`, `dbt build` or `dbt retry` whose selection contains a virtual `table` or `incremental` model fails in `on-run-start`, before any model is built, unless `_dbt_virtual_fps` or the `DBT_VIRTUAL_FPS` environment variable is set. `dbt-virtual build` and `dbt-virtual dbt` always set it, so the CLI is unaffected; so are `compile`, `parse`, `ls`, `docs` and `run-operation`, and selections with only views or routines.
- **Requires** the package's `on-run-start` hook: either `"{{ dbt_virtual.seed_incremental_clones() }}"` or `"{{ dbt_virtual.on_run_start() }}"` (both run the check, then seed clones).
- **Error you will see**: `dbt-virtual: require_cli_fingerprints is true but var('_dbt_virtual_fps') is not set, so N selected virtual table model(s) (...) would get physical names without upstream fingerprints ...`.

---

### `guard_shared_tables`
- **Type**: `boolean` (or a string rendering to `false` / `0` / `no`)
- **Default**: `true`
- **What it does**:
  A narrow write guard for runs without CLI fingerprints (no `_dbt_virtual_fps`, no `DBT_VIRTUAL_FPS`), see [tech debt](../tech_debt/bare_dbt_run_parse_time_fingerprint.md). In `on-run-start` (`on_run_start()` or `seed_incremental_clones()`), for each selected virtual `table` / `incremental` model it computes the run-time Merkle fingerprint from the graph. If the physical table the model would write is registered in `_environments` for another environment with a different fingerprint, the run fails before anything is built. A table only the current environment points at, or nobody, is never refused. Bare runs register the run-time fingerprint, so a rebuild with unchanged parents passes.
- **Does not cover**: names. A bare run still names `down__<own hash>`; the guard only stops it from overwriting another environment's table. Use `dbt-virtual dbt ...` or `DBT_VIRTUAL_FPS` for correct names. Tables registered by a bare run before this guard existed carry the alias suffix as fingerprint and are refused once, until rebuilt via the CLI.

---

### `build_lease_minutes`
- **Type**: `integer`
- **Default**: `120`
- **What it does**:
  Before a run seeds or builds a new incremental table, it takes a lease on the physical table name in `_locks`. If another environment's build holds a live lease on the same table, the run fails in `on-run-start`, before it touches any of those tables, and names that build. `on-run-end` removes the leases (`flush_registry`). A killed build, or a `dbt build` (plain, or through `dbt-virtual dbt`; not `dbt-virtual build` or `run`) whose `on-run-start` failed on a warehouse error, leaves its lease until this many minutes have passed. It never blocks the next build of the same environment, which removes it when it ends if it built an incremental in that physical schema. `drop-env` removes it at once, and so does `dbt run-operation virtual_release_build_leases --args '{env: pr_42}'` (`any_run: true` adds the run leases of [`interval` models](#metadbt_virtualinterval-model-config)); run that only when no build of that environment is running. Set it above your longest build. `0` turns the leases off. See `docs/decisions/20261228_build_leases_per_physical_table.md`.
- **Requires** the package's `on-run-start` hook: either `"{{ dbt_virtual.seed_incremental_clones() }}"` or `"{{ dbt_virtual.on_run_start() }}"`. `dbt-virtual build` and `dbt-virtual run --allow-changes` lease without it.
- **Does not cover** (`interval` models have a stricter lease, above): `table` models (each build replaces the table with the same SQL), `--full-refresh`, a `dbt retry` of a plain `dbt build` or of a partly successful microbatch model (dbt tells hooks nothing about what a retry selects; `dbt-virtual build` leaves the names for it), and two builds of the same environment at once (serialize those with a CI concurrency group).

---

### `clone_chain_fallback`

Default `true`. BigQuery allows 3 chained clones. Before cloning a table into a new fingerprint table, dbt-virtual reads the source's clone depth (`INFORMATION_SCHEMA.TABLES`) and uses `CREATE TABLE ... COPY` instead of `CLONE` when the new clone would be the 4th link; if the depth cannot be read, it clones and falls back to COPY on BigQuery's "chained clones" error. `false` turns this off (plain `CLONE`). Other adapters are not affected. See `docs/decisions/20261105_bigquery_clone_chain_copy.md`.

### `use_ctas_for_clone`
- **Type**: `boolean`
- **Default**: `false`
- **What it does**:
  On BigQuery, Snowflake and Databricks (experimental, see [Warehouse Support](warehouse_support.md)), seeds and adoptions use `CREATE TABLE ... AS SELECT *` instead of a zero-copy `CLONE`. Meant for engines without `CLONE`. On Snowflake and Databricks a target named `emulator` gets the same behaviour (`macros/adapters/dispatch.sql`, `*__clone_table_sql`); on BigQuery it does not, the emulator runs the real `CLONE` script. DuckDB and PostgreSQL always copy with `CREATE TABLE ... AS SELECT *`.

---

## 3. Model-Level Parameters (`config(...)`)

You can configure these parameters either in `dbt_project.yml` under `models:` (using `+param_name:`) or inside an individual model's `{{ config(...) }}` block:

### `virtual_env`
- **Type**: `boolean`
- **Default**: `false`
- **Example**:
  ```sql
  {{ config(materialized='incremental', virtual_env=true) }}
  ```
- **What it does**:
  Enables `dbt-virtual` for the model or routine. Models without `virtual_env: true` are completely ignored by `dbt-virtual` and behave like standard dbt models.

Virtual table and incremental models must keep dbt's alias equal to the model name. A custom `alias` (or a custom alias-generation macro) makes dbt `ref()` resolve to a different environment-view name than dbt-virtual creates; the planner and routing macro fail early with an error when they detect this configuration. Virtual model names must also be unique across the project (the planner fails on duplicates), because pointers are keyed by name.

---

### `virtual_location`
- **Type**: `string` (a BigQuery location such as `EU`, `US`, `europe-west1`)
- **Default**: the target's `location`, else none
- **What it does**:
  Location of the model's datasets in a project that sets [`physical_schemas_by_location`](#physical_schemas_by_location-multi-region-bigquery). Chooses the physical schema and registry of the model. Case is ignored. dbt-bigquery has no model-level `location` config, so this key is specific to dbt-virtual.

---

### `schema` (dbt's custom schema)
- **Type**: `string`
- **Default**: none
- **What it does**:
  For a virtual `table` / `incremental` model it decides where the **environment view** is created (the physical table always goes to `physical_schema`); for a routine it decides where the routine is created. The schema is looked up in [`env_schemas`](#env_schemas) for the current environment.

---

### `virtual_env_epoch`
- **Type**: `integer`
- **Default**: `1`
- **Example**:
  ```sql
  {{ config(materialized='incremental', virtual_env=true, virtual_env_epoch=2) }}
  ```
- **What it does**:
  Included in the Merkle-DAG fingerprint hash payload. Incrementing `virtual_env_epoch` (e.g. from `1` to `2`) forces a brand-new fingerprint (`<model>__<new_fp>`) without changing the model's SQL query—useful when external source data was backfilled out-of-band and you want to force a clean table version.

---

### `physical_version`
- **Type**: `string | None`
- **Default**: `None`
- **Example**:
  ```sql
  {{ config(materialized='incremental', virtual_env=true, physical_version='58cce796d2a1') }}
  ```
- **What it does**:
  SQLMesh-style version pinning. Overrides the computed SHA-256 fingerprint for this model with the exact `physical_version` string provided, pinning the model to `analytics_physical.<model>__58cce796d2a1`.

---

### `forward_only`
- **Type**: `boolean`
- **Default**: `false`
- **Example**:
  ```sql
  {{ config(materialized='incremental', virtual_env=true, forward_only=true) }}
  ```
- **What it does**:
  Marks the model as forward-only, pairing with `physical_version` or `virtual_add_columns` when evolving large incremental tables without historical backfills. Like dbt's `on_schema_change`, it is metadata about how later runs treat the table, so it is **not** part of the fingerprint: setting or changing it does not create a new physical table.

---

### `virtual_add_columns`
- **Type**: `list[string]`
- **Default**: `[]`
- **Example**:
  ```sql
  {{
    config(
      materialized='incremental',
      virtual_env=true,
      virtual_add_columns=['discount_amount NUMERIC', 'coupon_code STRING']
    )
  }}
  ```
- **What it does**:
  When you add new columns to an incremental model, `seed_incremental_clones()` first clones the existing `prod` table (`CREATE TABLE new_fp CLONE prod_fp`), which has the *old* column schema. When `virtual_add_columns` is specified, `seed_incremental_clones()` immediately runs:
  ```sql
  ALTER TABLE `analytics_physical`.`orders_metrics__newfp`
  ADD COLUMN IF NOT EXISTS discount_amount NUMERIC;
  ALTER TABLE `analytics_physical`.`orders_metrics__newfp`
  ADD COLUMN IF NOT EXISTS coupon_code STRING;
  ```
  before dbt executes the incremental `INSERT` / `MERGE`.

---

### Routine Materialization Parameters (`table_function`, `virtual_function`, `procedure`)

When virtualizing database routines:

```sql
{{
  config(
    materialized='table_function',
    parameters='min_orders INT64, start_date DATE',
    virtual_env=true
  )
}}
SELECT customer_id, orders
FROM {{ dbt_virtual.tvf_test_ref('orders_metrics') }}
WHERE orders >= min_orders
  AND order_date >= start_date
```

| Parameter | Used By | Description |
|---|---|---|
| `materialized` | `table_function`, `virtual_function`, `procedure` | Selects the routine materialization provided by `dbt-virtual`. Use `virtual_function` for scalar UDFs: on dbt-core 1.11+ the built-in `function` materialization replaces the package's `function` (see [Routines](routines_and_tvf_testing.md)). |
| `parameters` | All routines | Comma-separated SQL parameter signature (e.g. `"n INT64"` or `"min_o INT64"`). |
| `returns` | `virtual_function` (and Snowflake/Postgres `table_function`) | Return type declaration (e.g. `"INT64"` or `"TABLE(customer_id VARCHAR, orders NUMBER)"`). Not required for BigQuery `table_function` (which infers output columns from the `AS (SELECT ...)` query). |

Projects that keep their **own** routine materializations register them with [`register_routine_deployment`](routines_and_tvf_testing.md).

---

## 4. Runtime CLI / `dbt --vars` Variables

These internal variables are passed by the `dbt-virtual` CLI when invoking `dbt`, or can be passed manually via `dbt build --vars '{...}'`:

| Variable Name | Type | Description |
|---|---|---|
| `_dbt_virtual_fps` | `dict[str, str]` | Map of `{model_name: fingerprint}` computed by `dbt-virtual plan` / `build` (also written to `.dbt_virtual/fingerprints.json`). If omitted (bare `dbt run`), the physical name comes from a pure-Jinja fallback that dbt evaluates at parse time, without upstream fingerprints and with a different hash than the CLI's ([tech debt](../tech_debt/bare_dbt_run_parse_time_fingerprint.md)). |
| `_dbt_virtual_env` | `str` | Environment being built; set by `dbt-virtual build --env`. Wins over `vars.dbt_virtual.environment`. |
| `_dbt_virtual_release` | `str` | Release identifier (e.g. `"v2026.10.27"` or git SHA) recorded in `analytics_physical._releases` and `analytics_physical._environments` by `sync_env_view()` and `register_routine_deployment()`. |
| `_dbt_virtual_start` | `str` | Optional start timestamp/date of an incremental backfill window (`--start`), recorded in `analytics_physical._intervals`. What the run creates is `partial` (see [`complete_build_vars`](#complete_build_vars)). |
| `_dbt_virtual_end` | `str` | Optional end timestamp/date of an incremental backfill window (`--end`), recorded in `analytics_physical._intervals`. Same effect as `_dbt_virtual_start`. |
| `tvf_test_fixtures` | `bool` | When `true`, `{{ dbt_virtual.tvf_test_ref('model') }}` resolves to `<model>__fixture` so BigQuery TVFs can be unit-tested with `ANY TABLE` synthetic CTE inputs. |
