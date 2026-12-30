{% macro ensure_registry(location=none) -%}
  {#- Runs DDL only when the registry is missing or predates `schema_key`. It used to run the
      four-table DDL script for every model, i.e. one extra BigQuery job per model per run.
      `location` selects the registry of that location (`physical_schemas_by_location`). -#}
  {%- if execute -%}
    {%- set phys_schema = dbt_virtual.physical_schema_for(location) -%}
    {%- set releases_rel = adapter.get_relation(database=dbt_virtual.active_database(), schema=phys_schema, identifier='_releases') -%}
    {%- if releases_rel is none -%}
      {%- if dbt_virtual.create_location_for(location) is not none -%}
        {%- do dbt_virtual.exec_sql_statement(dbt_virtual.create_schema_if_not_exists_sql(phys_schema, dbt_virtual.create_location_for(location))) -%}
      {%- endif -%}
      {%- call statement('ensure_registry', fetch_result=False) -%}
        {{ dbt_virtual.ensure_registry_tables_sql(phys_schema) }}
      {%- endcall -%}
    {%- else -%}
      {%- do dbt_virtual.migrate_registry_if_old(location) -%}
    {%- endif -%}
  {%- endif -%}
{%- endmacro %}


{% macro migrate_registry_if_old(location=none, phys_schema=none) -%}
  {#- Adds the columns a registry written by an older dbt-virtual lacks (`schema_key`, `build_quality`,
      `sealed_at`). Never creates a missing registry, so read-only commands (`status`) can call it.
      Idempotent: the ALTERs are `ADD COLUMN IF NOT EXISTS`, and nothing runs for a current registry. -#}
  {%- if execute -%}
    {%- set phys_schema = phys_schema or dbt_virtual.physical_schema_for(location) -%}
    {%- set releases_rel = adapter.get_relation(database=dbt_virtual.active_database(), schema=phys_schema, identifier='_releases') -%}
    {%- if releases_rel is not none and adapter.get_columns_in_relation is defined -%}
      {%- set column_names = adapter.get_columns_in_relation(releases_rel) | map(attribute='name') | map('lower') | list -%}
      {%- set intervals_rel = adapter.get_relation(database=dbt_virtual.active_database(), schema=phys_schema, identifier='_intervals') -%}
      {%- set interval_columns = adapter.get_columns_in_relation(intervals_rel) | map(attribute='name') | map('lower') | list if intervals_rel is not none else [] -%}
      {%- if 'schema_key' not in column_names or 'build_quality' not in column_names or 'sealed_at' not in column_names or 'origin' not in interval_columns -%}
        {%- if model is defined and model and dbt_virtual.node_attr(model, 'resource_type', '') in ['model', 'snapshot', 'seed'] -%}
          {#- Inside a model's hooks dbt commits the transaction itself. (In an operation or an `on-run-end`
              hook `model` is the operation node, so it must be checked by resource type.) -#}
          {%- call statement('migrate_registry', fetch_result=False) -%}
            {{ dbt_virtual.registry_migrations_sql(phys_schema) }}
          {%- endcall -%}
        {%- else -%}
          {#- In an operation (`status`, `rollback`, `flush_registry`) nothing commits a statement block: the
              ALTERs would be rolled back when the connection closes, so run them with their own commit. -#}
          {%- do dbt_virtual.exec_ddl_dml(dbt_virtual.registry_migrations_sql(phys_schema)) -%}
        {%- endif -%}
      {%- endif -%}
    {%- endif -%}
  {%- endif -%}
{%- endmacro %}


{% macro on_run_start() -%}
  {#- The package's on-run-start hook: `on-run-start: ["{{ dbt_virtual.on_run_start() }}"]`.
      Checks `require_cli_fingerprints`, then seeds incremental clones for the selected models. -#}
  {%- do dbt_virtual.assert_cli_fingerprints() -%}
  {%- do dbt_virtual.assert_shared_tables_safe() -%}
  {%- do dbt_virtual.seed_incremental_clones() -%}
  {%- do dbt_virtual.prepare_intervals() -%}
  {%- do dbt_virtual.note_interval_parents() -%}
  {{ return('') }}
{%- endmacro %}


{% macro assert_cli_fingerprints() -%}
  {#-
    Guard for TECH_DEBT(bare_dbt_run_parse_time_fingerprint): without `_dbt_virtual_fps`, the
    physical name `<model>__<fp>` of a virtual table is generated at parse time and omits upstream
    fingerprints, so a bare `dbt run` after an upstream change rebuilds a downstream physical table
    in place, possibly one another environment's view points at.

    With `vars.dbt_virtual.require_cli_fingerprints: true`, a `run` / `build` / `retry` whose
    selection contains a virtual table or incremental model fails here, in on-run-start, before
    any model is built, unless `_dbt_virtual_fps` is set (`dbt-virtual build` always sets it).
    `compile`, `parse`, `ls`, `docs` and `run-operation` are not affected (`dbt-virtual plan`
    runs `dbt compile` without vars).
  -#}
  {%- if not execute -%}
    {{ return('') }}
  {%- endif -%}
  {%- if flags.WHICH is not defined or flags.WHICH not in ['run', 'build', 'retry'] -%}
    {{ return('') }}
  {%- endif -%}
  {#- The flag may be a rendered string, e.g. `"{{ env_var('DBT_VIRTUAL_STRICT', 'false') }}"`. -#}
  {%- set required = dbt_virtual.get_config().get('require_cli_fingerprints', false) -%}
  {%- if (required | string | trim | lower) not in ['true', '1', 'yes'] -%}
    {{ return('') }}
  {%- endif -%}
  {#- `--vars '{_dbt_virtual_fps: ...}'` (`dbt-virtual build` / `dbt-virtual dbt`) or the DBT_VIRTUAL_FPS env var. -#}
  {%- if dbt_virtual.get_precomputed_fps() -%}
    {{ return('') }}
  {%- endif -%}

  {%- set selected = selected_resources if selected_resources is defined else none -%}
  {%- set unguarded = [] -%}
  {%- set nodes_dict = graph.nodes if (graph is defined and graph.nodes is defined) else {} -%}
  {%- for node in nodes_dict.values() -%}
    {%- set node_cfg = dbt_virtual.node_attr(node, 'config', {}) -%}
    {%- if dbt_virtual.node_attr(node_cfg, 'materialized', '') in ['table', 'incremental']
          and (selected is none or dbt_virtual.node_attr(node, 'unique_id', '') in selected)
          and dbt_virtual.is_virtual_node(node) -%}
      {%- do unguarded.append(dbt_virtual.node_attr(node, 'name', '')) -%}
    {%- endif -%}
  {%- endfor -%}
  {%- if (unguarded | length) == 0 -%}
    {{ return('') }}
  {%- endif -%}

  {%- set names = unguarded | sort -%}
  {%- set shown = (names[:5] | join(', ')) ~ (', ...' if (names | length) > 5 else '') -%}
  {{ exceptions.raise_compiler_error(
    "dbt-virtual: require_cli_fingerprints is true but neither var('_dbt_virtual_fps') nor the DBT_VIRTUAL_FPS env var is set, so "
    ~ (names | length) ~ " selected virtual table model(s) (" ~ shown ~ ") would get physical "
    ~ "names without upstream fingerprints and could rebuild a table another environment points "
    ~ "at. Run `dbt-virtual build` or `dbt-virtual dbt <args>` (they pass _dbt_virtual_fps), export DBT_VIRTUAL_FPS=$(dbt-virtual plan --print-fps), or set "
    ~ "vars.dbt_virtual.require_cli_fingerprints to false."
  ) }}
{%- endmacro %}


{% macro assert_shared_tables_safe() -%}
  {#-
    Narrow write guard (`vars.dbt_virtual.guard_shared_tables`, default true) for
    TECH_DEBT(bare_dbt_run_parse_time_fingerprint). dbt names tables while parsing, so without
    CLI/env fingerprints (`dbt-virtual dbt ...`, `DBT_VIRTUAL_FPS`) a virtual table's physical name
    omits its parents' fingerprints. At execution the graph is available, so this computes the
    run-time Merkle fingerprint of every selected virtual table / incremental model and refuses to
    start the run when the physical table it is about to rewrite is registered in `_environments` for
    ANOTHER environment with a different fingerprint: the rewrite would change data that environment
    serves. A table only the current environment (or nobody) points at is never refused.
  -#}
  {%- if not execute -%}
    {{ return('') }}
  {%- endif -%}
  {%- if flags.WHICH is not defined or flags.WHICH not in ['run', 'build', 'retry'] -%}
    {{ return('') }}
  {%- endif -%}
  {%- set cfg = dbt_virtual.get_config() -%}
  {%- if (cfg.get('guard_shared_tables', true) | string | trim | lower) in ['false', '0', 'no', ''] -%}
    {{ return('') }}
  {%- endif -%}
  {%- set precomputed = dbt_virtual.get_precomputed_fps() -%}
  {%- set selected = selected_resources if selected_resources is defined else none -%}
  {%- set phys_schema = cfg.get('physical_schema') -%}
  {%- set runtime_fps = {} -%}
  {%- set nodes_dict = graph.nodes if (graph is defined and graph.nodes is defined) else {} -%}
  {%- for node in nodes_dict.values() -%}
    {%- set node_cfg = dbt_virtual.node_attr(node, 'config', {}) -%}
    {%- set node_name = dbt_virtual.node_attr(node, 'name', '') -%}
    {#- Nodes named from CLI/env fingerprints already carry the Merkle fingerprint in their name. -#}
    {%- if dbt_virtual.node_attr(node_cfg, 'materialized', '') in ['table', 'incremental']
          and node_name not in precomputed
          and (selected is none or dbt_virtual.node_attr(node, 'unique_id', '') in selected)
          and dbt_virtual.is_virtual_node(node) -%}
      {%- do runtime_fps.update({phys_schema ~ '.' ~ dbt_virtual.node_attr(node, 'alias', node_name): [node_name, dbt_virtual.get_fingerprint(node)]}) -%}
    {%- endif -%}
  {%- endfor -%}
  {%- if (runtime_fps | length) == 0 -%}
    {{ return('') }}
  {%- endif -%}
  {%- set env_rel = adapter.get_relation(database=target.database, schema=phys_schema, identifier='_environments') -%}
  {%- if env_rel is none -%}
    {{ return('') }}
  {%- endif -%}

  {%- set env_name = dbt_virtual.get_current_env() -%}
  {%- set id_list = [] -%}
  {%- for pid in runtime_fps.keys() -%}
    {%- do id_list.append("'" ~ pid ~ "'") -%}
  {%- endfor -%}
  {%- set pointer_query -%}
    SELECT physical_identifier, environment, fingerprint
    FROM {{ dbt_virtual.registry_relation(phys_schema, '_environments') }}
    WHERE resource_type = 'model'
      AND environment <> '{{ env_name }}'
      AND physical_identifier IN ({{ id_list | join(', ') }})
  {%- endset -%}
  {%- set pointer_rows = run_query(pointer_query) -%}
  {%- set conflicts = [] -%}
  {%- if pointer_rows -%}
    {%- for row in pointer_rows.rows -%}
      {%- set info = runtime_fps[row[0]] -%}
      {%- if (row[2] | string) != (info[1] | string) -%}
        {%- do conflicts.append(info[0] ~ ' (' ~ row[0] ~ '): environment ' ~ row[1] ~ ' registered fingerprint ' ~ row[2] ~ ', this run computes ' ~ info[1]) -%}
      {%- endif -%}
    {%- endfor -%}
  {%- endif -%}
  {%- if (conflicts | length) == 0 -%}
    {{ return('') }}
  {%- endif -%}
  {{ exceptions.raise_compiler_error(
    "dbt-virtual: refusing to rewrite physical table(s) another environment points at, because this run "
    ~ "has no CLI fingerprints and a parent changed: "
    ~ (conflicts | sort | join('; ')) ~ ". "
    ~ "Run through `dbt-virtual dbt <args>` (or `dbt-virtual build`), or export "
    ~ "DBT_VIRTUAL_FPS=$(dbt-virtual plan --print-fps) so tables are named with parent fingerprints; "
    ~ "or set vars.dbt_virtual.guard_shared_tables to false."
  ) }}
{%- endmacro %}


{% macro selected_virtual_incrementals(model_names=none) -%}
  {#- The virtual incremental models named in `model_names`, or else the ones this run selected. Under
      `dbt retry` dbt gives hooks an empty selection; the run being retried left the names in a var. -#}
  {%- if model_names is none and selected_resources is defined and (selected_resources | length) == 0 -%}
    {%- set model_names = var('_dbt_virtual_retry', none) or [] -%}
  {%- endif -%}
  {%- set found = [] -%}
  {%- set nodes = graph.nodes.values() if (graph is defined and graph.nodes is defined) else [] -%}
  {%- for node in nodes -%}
    {%- if dbt_virtual.is_virtual_node(node)
          and dbt_virtual.node_attr(dbt_virtual.node_attr(node, 'config', {}), 'materialized', '') == 'incremental' -%}
      {%- if model_names is not none -%}
        {%- if dbt_virtual.node_attr(node, 'name', '') in model_names -%}
          {%- do found.append(node) -%}
        {%- endif -%}
      {%- elif selected_resources is not defined or dbt_virtual.node_attr(node, 'unique_id', '') in selected_resources -%}
        {%- do found.append(node) -%}
      {%- endif -%}
    {%- endif -%}
  {%- endfor -%}
  {{ return(found) }}
{%- endmacro %}


{% macro seed_incremental_clones(model_names=none) -%}
  {%- do dbt_virtual.warn_if_experimental_adapter() -%}
  {#-
    Seeds new fingerprint tables of virtualized incremental models from `base_environment` ('prod')
    via zero-copy `CLONE`, BEFORE dbt materializes them.

    Run it from `on-run-start` (`"{{ dbt_virtual.on_run_start() }}"` or
    `"{{ dbt_virtual.seed_incremental_clones() }}"`, scoped to the selected resources) or as
    `dbt run-operation virtual_seed_incremental_clones`. The CLI's builds run it through `run_start()`.

    It cannot be a model pre-hook: dbt's incremental materializations (dbt-core and dbt-bigquery
    1.12) load `existing_relation` before `run_hooks(pre_hooks)`, so a clone made in a pre-hook is
    ignored and then replaced (`create or replace table` on BigQuery, "already exists" elsewhere).
  -#}
  {#- As an on-run-start hook (no `model_names`), also enforce `require_cli_fingerprints`, so
      projects configured with this hook before `on_run_start()` existed are protected too. -#}
  {%- if model_names is none -%}
    {%- do dbt_virtual.assert_cli_fingerprints() -%}
    {%- do dbt_virtual.assert_shared_tables_safe() -%}
  {%- endif -%}
  {%- if not execute -%}
    {{ return('') }}
  {%- endif -%}
  {#- `dbt compile` (and `dbt-virtual plan`) also run on-run-start hooks; only clone for runs that build. -#}
  {%- if model_names is none and flags.WHICH is defined and flags.WHICH not in ['run', 'build', 'retry'] -%}
    {{ return('') }}
  {%- endif -%}
  {%- if model_names is none -%}
    {#- Also here: dbt runs a project's own hook before `run_start`. -#}
    {%- do dbt_virtual.stop_if_promoted() -%}
    {%- do dbt_virtual.acquire_run_leases() -%}
  {%- endif -%}
  {#- `_dbt_virtual_seeded`: models an earlier pass of this build leased and seeded (or left for dbt to build
      in full). The hook runs twice in a CLI build of a project that lists it. A second look would take a fresh clone for the leftover of a failed run. -#}
  {%- set handled = var('_dbt_virtual_seeded', none) -%}
  {%- set candidates = [] -%}
  {%- for node in dbt_virtual.selected_virtual_incrementals(model_names) -%}
    {%- if dbt_virtual.node_attr(node, 'name', '') not in (handled or []) -%}
      {%- do candidates.append(node) -%}
    {%- endif -%}
  {%- endfor -%}
  {%- if (candidates | length) == 0 -%}
    {{ return('') }}
  {%- endif -%}

  {%- set cfg = dbt_virtual.get_config() -%}
  {%- set base_env = cfg.get('base_environment', 'prod') -%}
  {%- set env_name = dbt_virtual.get_current_env() -%}
  {%- set tracked = dbt_virtual.companion_entries() | length > 0 -%}
  {%- set full_builds = [] -%}
  {%- set has_window = dbt_virtual.build_has_window() -%}
  {%- if flags.FULL_REFRESH -%}
    {#- `--full-refresh` rebuilds every selected incremental from scratch (unless the model sets
        `full_refresh: false`): nothing is seeded, but companion state must still be checked. -#}
    {%- if tracked -%}
      {%- do dbt_virtual.ensure_companion_registry() -%}
      {%- for node in candidates -%}
        {%- if dbt_virtual.node_attr(dbt_virtual.node_attr(node, 'config', {}), 'full_refresh', none) != false
              and dbt_virtual.companion_full_build(node, env_name) -%}
          {%- do full_builds.append(dbt_virtual.node_attr(node, 'name', '')) -%}
        {%- endif -%}
      {%- endfor -%}
      {%- if (full_builds | length) > 0 -%}
        {%- do dbt_virtual.release_build_leases(candidates) -%}
        {%- do dbt_virtual.raise_companion_full_build(full_builds, env_name) -%}
      {%- endif -%}
    {%- endif -%}
    {%- if has_window -%}
      {%- do dbt_virtual.mark_gone_tables_partial(candidates) -%}
    {%- endif -%}
    {{ return('') }}
  {%- endif -%}
  {#- One registry per location: the base tables and the registered tables of a node are read
      from the registry of its own location. -#}
  {#- `acquire_run_leases()` above leased the `interval` tables. A run-operation (`model_names`) has no such lease. -#}
  {%- set run_leased = model_names is none and dbt_virtual.build_lease_minutes() > 0 -%}
  {%- set seed_info = {} -%}
  {%- set to_lease = {} -%}
  {%- for node in candidates -%}
    {%- set phys_schema = dbt_virtual.physical_schema_for_node(node) -%}
    {%- if phys_schema not in seed_info -%}
      {%- do dbt_virtual.ensure_registry(dbt_virtual.node_location(node)) -%}
      {#- DECISION(cross_project_promote_by_clone): with `physical_locations` the base environment's
          registry and tables may live in another project; they are read from there and cloned here. -#}
      {%- set base_loc = dbt_virtual.seed_base_location(base_env, phys_schema) -%}
      {%- do seed_info.update({phys_schema: dbt_virtual.seed_registry_info(phys_schema, base_env, base_loc['schema'], base_loc['database'])}) -%}
      {%- do seed_info[phys_schema].update({'base_loc': base_loc}) -%}
      {%- do to_lease.update({phys_schema: []}) -%}
    {%- endif -%}
    {%- set identifier = dbt_virtual.node_attr(node, 'alias', dbt_virtual.node_attr(node, 'name', '')) -%}
    {%- if (identifier not in seed_info[phys_schema]['registered']
            or (not has_window and seed_info[phys_schema]['registered'][identifier] == 'partial'))
          and not (run_leased and dbt_virtual.declares_interval(node)) -%}
      {%- do to_lease[phys_schema].append(identifier) -%}
    {%- endif -%}
  {%- endfor -%}

  {#- DECISION(build_leases_per_physical_table): lease the tables this run will create, then read the
      registry again: a build that held the lease has registered its table by the time it lets go. -#}
  {%- set leased = [] -%}
  {%- for phys_schema, identifiers in to_lease.items() -%}
    {%- if (identifiers | length) > 0 and dbt_virtual.build_lease_minutes() > 0 -%}
      {#- A conflict also gives back the run leases taken above, in every schema. -#}
      {%- do dbt_virtual.acquire_build_leases(phys_schema, identifiers, seed_info.keys() | list) -%}
      {%- do leased.append(phys_schema) -%}
      {%- do seed_info[phys_schema].update({'registered': dbt_virtual.physical_table_quality(phys_schema)}) -%}
    {%- endif -%}
  {%- endfor -%}

  {#- DECISION(dates_in_vars_make_new_objects_partial): before any table is touched, a run without a window stops
      at a `partial` incremental table, which it would only add to; `--full-refresh` rebuilds it. `full_refresh:
      false` and companion state keep appending. A partial table that is gone is simply built again. -#}
  {%- if not has_window and not tracked -%}
    {%- set partial_models = [] -%}
    {%- for node in candidates if dbt_virtual.appends_to_table(node)
          and dbt_virtual.node_attr(dbt_virtual.node_attr(node, 'config', {}), 'full_refresh', none) != false -%}
      {%- set phys_schema = dbt_virtual.physical_schema_for_node(node) -%}
      {%- set table_rel = dbt_virtual.incremental_table_relation(node, phys_schema) -%}
      {%- if seed_info[phys_schema]['registered'].get(table_rel.identifier) == 'partial'
            and dbt_virtual.find_physical_table(table_rel, true) is not none -%}
        {%- do partial_models.append(dbt_virtual.node_attr(node, 'name', '')) -%}
      {%- endif -%}
    {%- endfor -%}
    {%- if (partial_models | length) > 0 -%}
      {%- do dbt_virtual.release_build_leases(candidates) -%}
      {{ exceptions.raise_compiler_error(
        "dbt-virtual: the table(s) of " ~ (partial_models | sort | join(', ')) ~ " were built partially and this run has no "
        ~ "window. Nothing was dropped or added. To rebuild them in full, run again with `--full-refresh --select "
        ~ (partial_models | sort | join(' ')) ~ "`."
      ) }}
    {%- endif -%}
  {%- endif -%}

  {%- set created = {} -%}
  {%- set clones = [] -%}
  {%- set clone_sources = dbt_virtual.clone_source_days(candidates, seed_info) -%}
  {%- for node in candidates -%}
    {%- set phys_schema = dbt_virtual.physical_schema_for_node(node) -%}
    {%- set base_loc = seed_info[phys_schema]['base_loc'] -%}
    {%- set base_map = seed_info[phys_schema]['base_map'] -%}
    {%- set registered = seed_info[phys_schema]['registered'] -%}
    {%- set base_fp_map = seed_info[phys_schema]['base_fp_map'] -%}
    {%- set node_name = dbt_virtual.node_attr(node, 'name', '') -%}
    {%- set node_db = dbt_virtual.node_attr(node, 'database', target.database) -%}
    {%- set node_cfg = dbt_virtual.node_attr(node, 'config', {}) -%}
    {%- set target_rel = dbt_virtual.incremental_table_relation(node, phys_schema) -%}
    {%- set existing_target = dbt_virtual.find_physical_table(target_rel, target_rel.identifier in registered) -%}
    {%- if existing_target is not none and target_rel.identifier not in registered -%}
      {#- A table nobody points at, and whose lease this run just took, is a leftover of a run that
          failed after seeding (only a finished build registers its table): it holds base data
          without this version's delta. -#}
      {{ log("dbt-virtual: " ~ target_rel ~ " exists but was never registered (a previous run failed after seeding); re-seeding it.", info=True) }}
      {%- do dbt_virtual.exec_sql_statement(dbt_virtual.drop_object_if_exists_sql(existing_target, 'table')) -%}
      {%- if adapter.cache_dropped is defined -%}
        {%- do adapter.cache_dropped(existing_target) -%}
      {%- endif -%}
      {%- set existing_target = none -%}
    {%- endif -%}
    {#- The registry describes a table that is gone. -#}
    {%- if existing_target is none and target_rel.identifier in registered -%}
      {%- if registered[target_rel.identifier] == 'partial' and not has_window -%}
        {%- do created.setdefault(phys_schema, []).append(target_rel.identifier) -%}
      {%- elif registered[target_rel.identifier] != 'partial' and has_window -%}
        {%- do dbt_virtual.mark_tables_partial(phys_schema, [target_rel.identifier]) -%}
      {%- endif -%}
    {%- endif -%}
    {%- set cloned = false -%}
    {%- set base_ident = base_map.get(node_name, '') -%}
    {%- set base_table_name = base_ident.split('.')[-1] if base_ident else '' -%}
    {%- if base_table_name != '' and (base_table_name != target_rel.identifier or base_loc['cross']) and existing_target is none -%}
      {%- set source_rel = api.Relation.create(database=(base_loc['database'] if base_loc['cross'] else node_db), schema=(base_loc['schema'] if base_loc['cross'] else phys_schema), identifier=base_table_name, type='table') -%}
      {%- set shape_matches = true -%}
      {%- if adapter.is_replaceable is defined and adapter.parse_partition_by is defined -%}
        {#- A CLONE keeps the base table's partitioning and clustering; when the model changed
            them, clone + incremental would leave the old layout under the new fingerprint. -#}
        {%- set shape_matches = adapter.is_replaceable(
          source_rel,
          adapter.parse_partition_by(dbt_virtual.node_attr(node_cfg, 'partition_by', none)),
          dbt_virtual.node_attr(node_cfg, 'cluster_by', none)
        ) -%}
      {%- endif -%}
      {%- if not shape_matches -%}
        {{ log("dbt-virtual: not seeding " ~ target_rel ~ " from " ~ source_rel ~ ": partitioning or clustering changed, dbt will build it in full.", info=True) }}
      {%- elif adapter.get_relation(database=source_rel.database, schema=source_rel.schema, identifier=source_rel.identifier) is not none -%}
        {{ log("dbt-virtual: Seeding " ~ target_rel ~ " via zero-copy CLONE from " ~ source_rel, info=True) }}
        {%- do dbt_virtual.clone_or_copy_table(source_rel, target_rel) -%}
        {%- for col_spec in (dbt_virtual.node_attr(node_cfg, 'virtual_add_columns', []) or []) -%}
          {%- do dbt_virtual.exec_sql_statement("ALTER TABLE " ~ target_rel ~ " ADD COLUMN IF NOT EXISTS " ~ col_spec) -%}
        {%- endfor -%}
        {%- if target.type == 'bigquery' -%}
          {#- Table options the model sets are not carried over from the base table by CLONE. -#}
          {%- set table_options = [] -%}
          {%- if dbt_virtual.node_attr(node_cfg, 'require_partition_filter', none) is not none -%}
            {%- do table_options.append('require_partition_filter=' ~ (dbt_virtual.node_attr(node_cfg, 'require_partition_filter', false) | string | lower)) -%}
          {%- endif -%}
          {%- if dbt_virtual.node_attr(node_cfg, 'partition_expiration_days', none) is not none -%}
            {%- do table_options.append('partition_expiration_days=' ~ dbt_virtual.node_attr(node_cfg, 'partition_expiration_days', none)) -%}
          {%- endif -%}
          {%- if (table_options | length) > 0 -%}
            {%- do dbt_virtual.exec_sql_statement("ALTER TABLE " ~ target_rel ~ " SET OPTIONS (" ~ (table_options | join(', ')) ~ ")") -%}
          {%- endif -%}
        {%- endif -%}
        {#- dbt has already cached the schema listing; register the clone so the materialization
            and `is_incremental()` see it as an existing table. -#}
        {%- do adapter.cache_added(target_rel) -%}
        {%- do clones.append([node, source_rel.identifier]) -%}
        {%- set cloned = true -%}
      {%- endif -%}
    {%- endif -%}
    {%- if tracked and target_rel.identifier.startswith(node_name ~ '__') -%}
      {%- set new_fp = target_rel.identifier[((node_name ~ '__') | length):] -%}
      {#- `depart` saves the state the environment holds for the table it leaves, before the
          writes below replace it. It is true when this table is new to the environment. -#}
      {%- set moving = dbt_virtual.companion_depart(node, env_name, new_fp) -%}
      {%- if cloned -%}
        {#- The clone holds what the base table holds; the environment's state must say so too. -#}
        {%- do dbt_virtual.restore_companion_state(node_name, base_fp_map.get(node_name, ''), env_name, prefer_env=base_env) -%}
      {%- elif existing_target is none -%}
        {%- if dbt_virtual.companion_full_build(node, env_name) -%}
          {%- do full_builds.append(node_name) -%}
        {%- endif -%}
      {%- elif moving -%}
        {#- The table exists (another environment built it); this environment starts using it. -#}
        {%- do dbt_virtual.restore_companion_state(node_name, new_fp, env_name, prefer_env=base_env) -%}
      {%- endif -%}
    {%- endif -%}
  {%- endfor -%}
  {%- do dbt_virtual.inherit_intervals(clones, clone_sources) -%}
  {%- for phys_schema, tables in created.items() -%}
    {%- do dbt_virtual.note_created_tables(phys_schema, tables) -%}
  {%- endfor -%}
  {%- if (full_builds | length) > 0 -%}
    {%- do dbt_virtual.release_build_leases(candidates) -%}
    {%- do dbt_virtual.raise_companion_full_build(full_builds, env_name) -%}
  {%- endif -%}
  {%- if handled is not none -%}
    {%- for node in candidates -%}
      {%- do handled.append(dbt_virtual.node_attr(node, 'name', '')) -%}
    {%- endfor -%}
  {%- endif -%}
  {{ return('') }}
{%- endmacro %}


{% macro incremental_table_relation(node, phys_schema) -%}
  {{ return(api.Relation.create(
    database=dbt_virtual.node_attr(node, 'database', target.database),
    schema=dbt_virtual.node_attr(node, 'schema', phys_schema),
    identifier=dbt_virtual.node_attr(node, 'alias', dbt_virtual.node_attr(node, 'name', '')),
    type='table'
  )) }}
{%- endmacro %}


{% macro find_physical_table(table_rel, is_registered) -%}
  {%- set existing = adapter.get_relation(database=table_rel.database, schema=table_rel.schema, identifier=table_rel.identifier) -%}
  {%- if existing is none and is_registered and adapter.get_columns_in_relation is defined
        and (adapter.get_columns_in_relation(table_rel) | length) > 0 -%}
    {#- Not in the schema listing dbt cached at the start, but there: another build finished it since. -#}
    {%- do adapter.cache_added(table_rel) -%}
    {{ return(table_rel) }}
  {%- endif -%}
  {{ return(existing) }}
{%- endmacro %}


{% macro clone_if_new_fp() -%}
  {#-
    Deprecated pre-hook kept so existing `+pre-hook` configs keep working. Seeding moved to
    `seed_incremental_clones()` (on-run-start / CLI), because a clone made here is ignored by the
    incremental materialization. When the table is still missing at this point, dbt does a full
    build, which is correct but not zero-copy; say so.
  -#}
  {%- if not execute or not dbt_virtual.is_virtual_node(model) -%}
    {{ return('') }}
  {%- endif -%}
  {%- set node_cfg = dbt_virtual.node_attr(model, 'config', {}) -%}
  {%- if dbt_virtual.node_attr(node_cfg, 'materialized', '') != 'incremental' or flags.FULL_REFRESH -%}
    {{ return('') }}
  {%- endif -%}
  {%- if adapter.get_relation(database=this.database, schema=this.schema, identifier=this.identifier) is none -%}
    {{ log("dbt-virtual: " ~ this ~ " was not seeded before the run; dbt will fully build it. Add `{{ dbt_virtual.seed_incremental_clones() }}` to on-run-start or use `dbt-virtual build` to clone from the base environment.", info=True) }}
  {%- endif -%}
  {{ return('') }}
{%- endmacro %}


{% macro virtual_is_incremental() -%}
  {#- Name used in docs/guides/getting_started.md. Once `seed_incremental_clones()` has cloned the
      base table before the run, dbt's own `is_incremental()` is already True. This package must not
      define a macro named `is_incremental`: a non-root package macro replaces dbt's builtin in the
      global namespace, so every incremental model would depend on `dbt_virtual.is_incremental` and
      count as `state:modified.macros` against a manifest without the package. -#}
  {{ return(dbt.is_incremental()) }}
{%- endmacro %}


{% macro sync_env_view() -%}
  {#-
    Post-hook for virtualized table/incremental models:
    For virtualized `view` models, only registers the view (see `register_view_deployment`).
    1. Creates/updates the virtual view `<env_schema>.<model_name>` -> `SELECT * FROM <this>`.
    2. Upserts the environment pointer in `<physical_schema>._environments`.
    3. Records the release entry in `<physical_schema>._releases` when `_dbt_virtual_release` is set.
  -#}
  {%- if not execute or not dbt_virtual.is_virtual_node(model) -%}
    {{ return('') }}
  {%- endif -%}

  {%- set node_cfg = dbt_virtual.node_attr(model, 'config', {}) -%}
  {%- set mat = dbt_virtual.node_attr(node_cfg, 'materialized', '') -%}
  {%- if mat == 'view' -%}
    {#- A virtual view is built in the environment schema by dbt; record it so promote, rollback
        and init-env can create it in other environments. -#}
    {{ return(dbt_virtual.register_view_deployment(model, this)) }}
  {%- endif -%}
  {%- if mat not in ['table', 'incremental'] -%}
    {{ return('') }}
  {%- endif -%}

  {%- set cfg = dbt_virtual.get_config() -%}
  {%- set phys_schema = dbt_virtual.physical_schema_for_node(model) -%}
  {%- set node_loc = dbt_virtual.node_location(model) -%}
  {%- set env_name = dbt_virtual.get_current_env() -%}
  {%- set schema_key = dbt_virtual.node_schema_key(model) -%}
  {%- set env_schema = dbt_virtual.env_schema_for(env_name, schema_key) -%}
  {#- Register the fingerprint that is actually in the physical name. Without CLI-precomputed
      fingerprints, the alias is generated at parse time (`execute` is False, so no parent walk)
      while `get_fingerprint` at run time walks parents; the two differ for any model with parents. -#}
  {%- set fp_prefix = model.name ~ '__' -%}
  {%- if this.identifier.startswith(fp_prefix) and model.name in dbt_virtual.get_precomputed_fps() -%}
    {%- set fp = this.identifier[(fp_prefix | length):] -%}
  {%- else -%}
    {#- Bare run: register the run-time Merkle fingerprint (the alias suffix has no parents in it),
        so `assert_shared_tables_safe` can tell a rebuild with unchanged parents from one with changed parents. -#}
    {%- set fp = dbt_virtual.runtime_fingerprint(model) -%}
  {%- endif -%}
  {%- set release_id = var('_dbt_virtual_release', '') -%}
  {#- `batch` mode: only the view is created here; `flush_registry` (on-run-end) writes the rows. -#}
  {%- set batched = dbt_virtual.use_batched_registry() -%}

  {%- if not batched -%}
    {%- do dbt_virtual.ensure_registry(node_loc) -%}
    {#- `flush_registry` checks this in batch mode. Only incrementals are leased. -#}
    {%- if mat == 'incremental' and dbt_virtual.interval_tables_lost_by_this_run([model]) | length > 0 -%}
      {{ exceptions.raise_compiler_error(
        "dbt-virtual: a newer run took over the table of " ~ model.name ~ " after this run wrote it. It was not registered by this run.") }}
    {%- endif -%}
  {%- endif -%}

  {%- set existing_env_rel = adapter.get_relation(database=this.database, schema=env_schema, identifier=model.name) -%}
  {%- if existing_env_rel is none and adapter.check_schema_exists is defined and not adapter.check_schema_exists(this.database, env_schema) -%}
    {#- Unmapped environments (`pr_42` -> `<base_schema>_pr_42`) may not have a schema yet. -#}
    {%- if dbt_virtual.create_location_for(node_loc) is not none -%}
      {%- do dbt_virtual.exec_sql_statement(dbt_virtual.create_schema_if_not_exists_sql(env_schema, dbt_virtual.create_location_for(node_loc))) -%}
    {%- else -%}
      {%- do adapter.create_schema(api.Relation.create(database=this.database, schema=env_schema)) -%}
    {%- endif -%}
  {%- endif -%}
  {%- set drop_legacy_tbl_stmt = '' -%}
  {%- if existing_env_rel is not none and existing_env_rel.type is defined and existing_env_rel.type == 'table' -%}
    {%- set drop_legacy_tbl_stmt = dbt_virtual.drop_object_if_exists_sql(existing_env_rel, 'table') ~ ';\n' -%}
  {%- endif -%}

  {%- set view_rel = api.Relation.create(
    database=this.database,
    schema=env_schema,
    identifier=model.name,
    type='view'
  ) -%}

  {#- Column descriptions are set through the adapter, which needs the view to exist: only then
      create the view now. Otherwise the view DDL stays in the returned hook SQL. -#}
  {%- set create_now = target.type == 'bigquery' and (dbt_virtual.env_view_column_docs(model) | length) > 0 -%}
  {%- if create_now -%}
    {%- if (drop_legacy_tbl_stmt | trim) != '' -%}
      {%- do dbt_virtual.exec_sql_statement(drop_legacy_tbl_stmt) -%}
    {%- endif -%}
    {%- do dbt_virtual.create_env_view(view_rel, this, model, phys_schema, []) -%}
  {%- else -%}
    {%- do dbt_virtual.finalize_env_view(view_rel, model, phys_schema, []) -%}
  {%- endif -%}

  {#- Read before the statements below run: the pointers as the build found them. A windowed / `--empty` build is
      marked `partial`, so promote refuses it (guards.sql). -#}
  {%- set quality = none -%}
  {%- if not batched -%}
    {%- set quality = dbt_virtual.object_build_quality(
      dbt_virtual.registry_before_write(phys_schema, [model]), model, 'model', fp, phys_schema ~ '.' ~ this.identifier
    ) -%}
  {%- endif -%}

  {%- set sql_statements -%}
    {%- if not create_now %}
    {{ drop_legacy_tbl_stmt }}{{ dbt_virtual.create_or_replace_view_sql(view_rel, this, model) }}{% if not batched %};{% endif %}
    {%- endif %}
    {%- if not batched %}
    {%- if quality == 'partial' and not dbt_virtual.appends_to_table(model) %}
    {{ dbt_virtual.mark_tables_partial_sql(phys_schema, [this.identifier]) | join(';\n') }};
    {%- endif %}

    {{ dbt_virtual.upsert_environment_pointers_sql(phys_schema, env_name, [{
      'name': model.name, 'resource_type': 'model', 'fingerprint': fp,
      'physical_identifier': phys_schema ~ '.' ~ this.identifier, 'release_id': release_id,
      'schema_key': schema_key, 'build_quality': quality
    }]) }};

    {%- if release_id != '' %}
    INSERT INTO {{ dbt_virtual.registry_relation(phys_schema, '_releases') }} (
      release_id,
      source_environment,
      target_environment,
      model_name,
      resource_type,
      dependency_tier,
      fingerprint,
      physical_identifier,
      routine_ddl_template,
      status,
      created_at,
      promoted_at,
      rolled_back_at,
      schema_key,
      build_quality
    ) VALUES (
      '{{ release_id }}',
      '{{ env_name }}',
      NULL,
      '{{ model.name }}',
      'model',
      2,
      '{{ fp }}',
      '{{ phys_schema }}.{{ this.identifier }}',
      NULL,
      'candidate',
      {{ dbt_virtual.current_timestamp_sql() }},
      NULL,
      NULL,
      {{ dbt_virtual.sql_nullable_literal(schema_key) }},
      '{{ quality }}'
    );
    {%- endif %}

    {%- set start_ts = var('_dbt_virtual_start', '') -%}
    {%- set end_ts = var('_dbt_virtual_end', '') -%}
    {%- if start_ts != '' and end_ts != '' and not dbt_virtual.records_days(model) %}
    INSERT INTO {{ dbt_virtual.registry_relation(phys_schema, '_intervals') }} (
      model_name,
      fingerprint,
      physical_identifier,
      start_ts,
      end_ts,
      recorded_at
    ) VALUES (
      '{{ model.name }}',
      '{{ fp }}',
      '{{ phys_schema }}.{{ this.identifier }}',
      '{{ start_ts }}',
      '{{ end_ts }}',
      {{ dbt_virtual.current_timestamp_sql() }}
    );
    {%- endif %}
    {%- endif %}
  {%- endset -%}

  {{ return(sql_statements) }}
{%- endmacro %}


{% macro register_routine_deployment(node, target_relation, routine_type, body_sql, ddl=none) -%}
  {#-
    Records a deployed routine in `_environments` (and `_releases` when a release is being built)
    with a DDL template that `virtual_promote` / `virtual_rollback` replay in other environments.

    Public API for projects with their own routine materializations: call it after the CREATE
    statement, passing the executed statement as `ddl` when it differs from what
    `create_routine_ddl_sql` would generate (e.g. a minified body). No-op for non-virtual nodes.
  -#}
  {%- if execute and dbt_virtual.is_virtual_node(node) -%}
    {%- set cfg = dbt_virtual.get_config() -%}
    {%- set phys_schema = dbt_virtual.physical_schema_for_node(node) -%}
    {%- set env_name = dbt_virtual.get_current_env() -%}
    {%- set schema_key = dbt_virtual.node_schema_key(node) -%}
    {%- set fp = dbt_virtual.get_fingerprint(node) -%}
    {%- set release_id = var('_dbt_virtual_release', '') -%}
    {%- do dbt_virtual.ensure_registry(dbt_virtual.node_location(node)) -%}

    {%- set node_cfg = dbt_virtual.node_attr(node, 'config', {}) -%}
    {%- set params_sig = dbt_virtual.node_attr(node_cfg, 'parameters', '') -%}
    {%- set returns_sig = dbt_virtual.node_attr(node_cfg, 'returns', '') -%}

    {%- if routine_type == 'function' -%}
      {%- set dep_tier = 1 -%}
    {%- elif routine_type == 'table_function' -%}
      {%- set dep_tier = 3 -%}
    {%- else -%}
      {%- set dep_tier = 4 -%}
    {%- endif -%}

    {%- if ddl is not none and (ddl | trim) != '' -%}
      {%- set full_ddl = ddl | trim -%}
    {%- else -%}
      {%- set full_ddl = dbt_virtual.create_routine_ddl_sql(
        routine_type,
        target_relation | string,
        params_sig,
        returns_sig,
        body_sql
      ) -%}
    {%- endif -%}

    {%- set ddl_template = dbt_virtual.env_placeholders_sql(full_ddl, env_name) -%}
    {%- if graph is defined and graph.nodes is defined -%}
      {%- for parent_uid in (dbt_virtual.node_attr(dbt_virtual.node_attr(node, 'depends_on', {}), 'nodes', []) or []) -%}
        {%- set parent = graph.nodes.get(parent_uid) -%}
        {%- if parent is not none and dbt_virtual.node_attr(parent, 'resource_type', '') == 'model' and not dbt_virtual.is_virtual_node(parent) -%}
          {{ log("dbt-virtual WARNING: routine " ~ node.name ~ " reads non-virtual model " ~ dbt_virtual.node_attr(parent, 'name', parent_uid) ~ "; after promotion it still reads the copy built in env " ~ env_name ~ ". Virtualize its dependencies.", info=True) }}
        {%- endif -%}
      {%- endfor -%}
    {%- endif -%}

    {#- Batch mode: `flush_registry` recomputes this DDL from the node. An explicit `ddl` cannot be
        recomputed there, so it is still written here. -#}
    {%- if (ddl is none or (ddl | trim) == '') and dbt_virtual.use_batched_registry() -%}
      {{ return('') }}
    {%- endif -%}

    {%- set quality = dbt_virtual.object_build_quality(
      dbt_virtual.registry_before_write(phys_schema, [node]), node, routine_type, fp,
      target_relation.schema ~ '.' ~ target_relation.identifier
    ) -%}
    {%- call statement('register_routine_env', fetch_result=False) -%}
      {{ dbt_virtual.upsert_environment_pointers_sql(phys_schema, env_name, [{
        'name': node.name, 'resource_type': routine_type, 'fingerprint': fp,
        'physical_identifier': target_relation.schema ~ '.' ~ target_relation.identifier, 'release_id': release_id,
        'schema_key': schema_key, 'build_quality': quality
      }]) }};

      {%- if release_id != '' %}
      INSERT INTO {{ dbt_virtual.registry_relation(phys_schema, '_releases') }} (
        release_id,
        source_environment,
        target_environment,
        model_name,
        resource_type,
        dependency_tier,
        fingerprint,
        physical_identifier,
        routine_ddl_template,
        status,
        created_at,
        promoted_at,
        rolled_back_at,
        schema_key,
        build_quality
      ) VALUES (
        '{{ release_id }}',
        '{{ env_name }}',
        NULL,
        '{{ node.name }}',
        '{{ routine_type }}',
        {{ dep_tier }},
        '{{ fp }}',
        '{{ target_relation.schema }}.{{ target_relation.identifier }}',
        {{ dbt_virtual.sql_string_literal(ddl_template) }},
        'candidate',
        {{ dbt_virtual.current_timestamp_sql() }},
        NULL,
        NULL,
        {{ dbt_virtual.sql_nullable_literal(schema_key) }},
        '{{ quality }}'
      );
      {%- endif %}

    {%- endcall -%}
  {%- endif -%}
{%- endmacro %}


{% macro register_view_deployment(node, target_relation, body_sql=none) -%}
  {#-
    Returns the SQL (for a post-hook) that records a virtual `view` model in `_environments` (and
    `_releases` when a release is being built) with a `CREATE OR REPLACE VIEW` template, which
    `virtual_promote` / `virtual_rollback` / `virtual_init_env` replay in other environments.
    References to virtual objects in the template are per-object placeholders, resolved per target
    environment (see `env_placeholders_sql`). `resource_type` is `view`.
  -#}
  {%- if not execute or not dbt_virtual.is_virtual_node(node) -%}
    {{ return('') }}
  {%- endif -%}
  {%- set view_loc = dbt_virtual.node_location(node) -%}
  {%- set phys_schema = dbt_virtual.physical_schema_for(view_loc) -%}
  {%- set env_name = dbt_virtual.get_current_env() -%}
  {%- set schema_key = dbt_virtual.node_schema_key(node) -%}
  {%- set fp = dbt_virtual.get_fingerprint(node) -%}
  {%- set release_id = var('_dbt_virtual_release', '') -%}
  {%- do dbt_virtual.ensure_registry(view_loc) -%}

  {%- set body = body_sql if body_sql is not none else (dbt_virtual.node_attr(node, 'compiled_code', '') or dbt_virtual.node_attr(node, 'compiled_sql', '')) -%}
  {%- set body = (body | string | trim).rstrip(';') -%}
  {%- if body == '' -%}
    {{ exceptions.raise_compiler_error("dbt-virtual: no compiled SQL available to register view '" ~ dbt_virtual.node_attr(node, 'name', '') ~ "'.") }}
  {%- endif -%}
  {%- set ddl = 'CREATE OR REPLACE VIEW ' ~ target_relation ~ ' AS\n' ~ body -%}
  {%- set ddl_template = dbt_virtual.env_placeholders_sql(ddl, env_name) -%}
  {%- set phys_ident = target_relation.schema ~ '.' ~ target_relation.identifier -%}
  {%- set quality = dbt_virtual.object_build_quality(
    dbt_virtual.registry_before_write(phys_schema, [node]), node, 'view', fp, phys_ident
  ) -%}

  {%- set sql_statements -%}
    {{ dbt_virtual.upsert_environment_pointers_sql(phys_schema, env_name, [{
      'name': node.name, 'resource_type': 'view', 'fingerprint': fp,
      'physical_identifier': phys_ident, 'release_id': release_id,
      'schema_key': schema_key, 'build_quality': quality
    }]) }};

    {%- if release_id != '' %}
    INSERT INTO {{ dbt_virtual.registry_relation(phys_schema, '_releases') }} (
      release_id,
      source_environment,
      target_environment,
      model_name,
      resource_type,
      dependency_tier,
      fingerprint,
      physical_identifier,
      routine_ddl_template,
      status,
      created_at,
      promoted_at,
      rolled_back_at,
      schema_key,
      build_quality
    ) VALUES (
      '{{ release_id }}',
      '{{ env_name }}',
      NULL,
      '{{ node.name }}',
      'view',
      2,
      '{{ fp }}',
      '{{ phys_ident }}',
      {{ dbt_virtual.sql_string_literal(ddl_template) }},
      'candidate',
      {{ dbt_virtual.current_timestamp_sql() }},
      NULL,
      NULL,
      {{ dbt_virtual.sql_nullable_literal(schema_key) }},
      '{{ quality }}'
    );
    {%- endif %}

  {%- endset -%}
  {{ return(sql_statements) }}
{%- endmacro %}


{% macro seed_base_location(base_env, phys_schema) -%}
  {#- Where `base_env`'s registry and tables live, and whether that differs from this environment's
      location (`physical_locations`). Without `physical_locations` it never does. -#}
  {%- if not (dbt_virtual.get_config().get('physical_locations') or {}) -%}
    {{ return({'cross': false, 'database': none, 'schema': none}) }}
  {%- endif -%}
  {%- set base_loc = dbt_virtual.physical_location(base_env) -%}
  {%- set here = {'database': dbt_virtual.active_database(), 'schema': phys_schema} -%}
  {%- if dbt_virtual.same_location(base_loc, here) -%}
    {{ return({'cross': false, 'database': none, 'schema': none}) }}
  {%- endif -%}
  {{ return({'cross': true, 'database': base_loc['database'], 'schema': base_loc['schema']}) }}
{%- endmacro %}


{% macro seed_registry_info(phys_schema, base_env, base_schema=none, base_database=none) -%}
  {#- What `seed_incremental_clones` needs from one registry: the physical table `base_env` points
      at per model, and (`registered`) the tables some environment or release points at, i.e. written by a build
      that finished, with their latest `build_quality`. A `partial` base table (windowed or `--empty` build) is left out, as in the plan: a clone
      would hand its missing rows to another environment. A base registry in another project may predate
      `build_quality`, and is not migrated from here. -#}
  {%- set has_quality = base_database is none or dbt_virtual.registry_has_build_quality(base_schema, base_database) -%}
  {%- set base_query -%}
    SELECT model_name, physical_identifier, fingerprint{{ ', build_quality' if has_quality }}
    FROM {{ dbt_virtual.registry_relation(base_schema or phys_schema, '_environments', base_database) }}
    WHERE environment = '{{ base_env }}'
      AND resource_type = 'model'
  {%- endset -%}
  {#- The base registry may not exist yet (or not be visible to this service account). -#}
  {%- if base_database is not none and adapter.get_relation(database=base_database, schema=base_schema, identifier='_environments') is none -%}
    {{ log("dbt-virtual: base registry " ~ base_database ~ "." ~ base_schema ~ " not found; nothing to seed from.", info=True) }}
    {%- set base_rows = none -%}
  {%- else -%}
    {%- set base_rows = run_query(base_query) -%}
  {%- endif -%}
  {%- set base_map = {} -%}
  {%- set base_fp_map = {} -%}
  {%- if base_rows -%}
    {%- for row in base_rows.rows -%}
      {%- if dbt_virtual.row_value(row, 3, '') == 'partial' -%}
        {{ log("dbt-virtual: not seeding " ~ row[0] ~ " from " ~ base_env ~ ": its table there was built partially.", info=True) }}
      {%- else -%}
        {%- do base_map.update({row[0]: row[1]}) -%}
        {%- do base_fp_map.update({row[0]: dbt_virtual.row_value(row, 2, '')}) -%}
      {%- endif -%}
    {%- endfor -%}
  {%- endif -%}

  {{ return({'base_map': base_map, 'base_fp_map': base_fp_map, 'registered': dbt_virtual.physical_table_quality(phys_schema)}) }}
{%- endmacro %}


{% macro registry_has_build_quality(schema, database) -%}
  {#- False for a registry written by a release older than the column. -#}
  {%- set env_rel = adapter.get_relation(database=database, schema=schema, identifier='_environments') -%}
  {%- if env_rel is none or adapter.get_columns_in_relation is not defined -%}
    {{ return(true) }}
  {%- endif -%}
  {{ return('build_quality' in (adapter.get_columns_in_relation(env_rel) | map(attribute='name') | map('lower') | list)) }}
{%- endmacro %}


{% macro physical_table_quality(phys_schema, database=none) -%}
  {#- {physical table: `build_quality` of its latest registration}, for every table an environment or release
      points at. A row without a quality (`adopt` writes none, and rows can be older than the column) says nothing
      about the table, so it never wins over one that has it; the value is none when no row has it. -#}
  {%- set quality = 'build_quality' if dbt_virtual.registry_has_build_quality(phys_schema, database or dbt_virtual.active_database()) else 'NULL AS build_quality' -%}
  {#- One row per table comes back: `_releases` keeps every release ever built. -#}
  {%- set quality_query -%}
    SELECT physical_identifier, build_quality FROM (
      SELECT physical_identifier, build_quality, ROW_NUMBER() OVER (PARTITION BY physical_identifier ORDER BY CASE WHEN build_quality IS NULL THEN 1 ELSE 0 END, ts DESC) AS rn FROM (
      SELECT physical_identifier, {{ quality }}, updated_at AS ts FROM {{ dbt_virtual.registry_relation(phys_schema, '_environments', database) }} WHERE resource_type = 'model'
      UNION ALL
      SELECT physical_identifier, {{ quality }}, created_at AS ts FROM {{ dbt_virtual.registry_relation(phys_schema, '_releases', database) }} WHERE resource_type = 'model'
      ) AS q
    ) AS ranked
    WHERE rn = 1
  {%- endset -%}
  {%- set quality_rows = run_query(quality_query) -%}
  {%- set latest = {} -%}
  {%- if quality_rows -%}
    {%- for r in quality_rows.rows -%}
      {%- do latest.update({r[0].split('.')[-1]: r[1]}) -%}
    {%- endfor -%}
  {%- endif -%}
  {{ return(latest) }}
{%- endmacro %}
