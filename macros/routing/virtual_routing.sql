{% macro virtual_database_name(custom_database_name, node) -%}
  {#- DECISION(cross_project_promote_by_clone): a virtual node is built in the database of the
      current environment's location (`physical_locations`), e.g. the CI project for `pr_42`.
      Use from `generate_database_name`; without `physical_locations` it is `target.database`. -#}
  {%- if dbt_virtual.is_virtual_node(node) -%}
    {{ return(dbt_virtual.active_database()) }}
  {%- endif -%}
  {{ return(custom_database_name if custom_database_name is not none else target.database) }}
{%- endmacro %}


{% macro virtual_schema_name(custom_schema_name, node) -%}
  {%- if dbt_virtual.is_virtual_node(node) -%}
    {%- set node_cfg = dbt_virtual.node_attr(node, 'config', {}) -%}
    {%- set mat = dbt_virtual.node_attr(node_cfg, 'materialized', 'view') -%}
    {%- set cfg = dbt_virtual.get_config() -%}
    {%- do dbt_virtual.assert_node_location(node) -%}
    {%- if mat in ['table', 'incremental'] -%}
      {#- The physical schema of the node's location (`physical_schemas_by_location`). -#}
      {{ return(dbt_virtual.physical_schema_for_node(node)) }}
    {%- else -%}
      {#- Routines (table_function, function, procedure) and views deploy to the environment
          schema of their custom schema (see `env_schema_for`). -#}
      {{ return(dbt_virtual.env_schema_for(none, custom_schema_name)) }}
    {%- endif -%}
  {%- endif -%}

  {%- if custom_schema_name is none -%}
    {{ return(target.schema) }}
  {%- else -%}
    {{ return(target.schema ~ '_' ~ (custom_schema_name | trim)) }}
  {%- endif -%}
{%- endmacro %}


{% macro virtual_alias_name(custom_alias_name, node) -%}
  {%- set base_name = (custom_alias_name | trim) if custom_alias_name is not none else dbt_virtual.node_attr(node, 'name', '') -%}
  {%- if dbt_virtual.is_virtual_node(node) -%}
    {%- set node_cfg = dbt_virtual.node_attr(node, 'config', {}) -%}
    {%- set mat = dbt_virtual.node_attr(node_cfg, 'materialized', 'view') -%}
    {%- if mat in ['table', 'incremental'] -%}
      {%- if base_name != dbt_virtual.node_attr(node, 'name', '') -%}
        {{ exceptions.raise_compiler_error(
          "dbt-virtual: custom aliases are not supported for virtual table models. Remove alias from model '"
          ~ dbt_virtual.node_attr(node, 'name', '') ~ "' so refs resolve to the environment view."
        ) }}
      {%- endif -%}
      {#- TECH_DEBT(bare_dbt_run_parse_time_fingerprint): dbt calls this with `execute` False, so
          without CLI `_dbt_virtual_fps` the suffix omits upstream fingerprints. -#}
      {%- set fp = dbt_virtual.get_fingerprint(node) -%}
      {{ return(base_name ~ '__' ~ fp) }}
    {%- endif -%}
  {%- endif -%}
  {{ return(base_name) }}
{%- endmacro %}


{% macro virtual_ref() -%}
  {#-
    DECISION(default_ref_resolution_env_view):
    Configurable ref() resolution for virtualized models (see docs/specs/20261027_routing_ref_modes_and_clone_seeding.md):
    - Mode A ('env_view', default): resolves virtualized table models to <env_schema>.<model_name>
      so downstream views & TVFs read the virtual environment view and swap instantaneously on promote/rollback.
      A parent deferred with `--defer` can resolve elsewhere, see `deferred_parent_relation`.
    - Mode B ('physical'): resolves directly to <physical_schema>.<model_name>__<fp>.
    - Mode C ('hybrid'): physical tables bind to <physical_schema>.<model_name>__<fp>, routines/views bind to <env_schema>.<model_name>.
  -#}
  {%- set raw_rel = builtins.ref(*varargs, **kwargs) -%}
  {%- set cfg = dbt_virtual.get_config() -%}
  {%- if not cfg.get('enabled', true) -%}
    {{ return(raw_rel) }}
  {%- endif -%}

  {%- set mode = cfg.get('ref_resolution', 'env_view') -%}
  {#- Validate at parse time too, so a bad value fails `dbt parse` and not only `dbt run`.
      `explicit` was documented as "ref() untouched, call virtual_ref yourself", but
      virtual_ref is also what the project's `ref()` override calls, so a call site cannot be told
      apart from an override call; it silently behaved like `physical`. See
      docs/decisions/20261105_ref_resolution_explicit_is_rejected.md. -#}
  {%- if mode == 'explicit' -%}
    {{ exceptions.raise_compiler_error(
      "dbt-virtual: ref_resolution 'explicit' is not supported (it used to behave exactly like 'physical'). "
      ~ "Use 'env_view' (default), 'physical', or 'hybrid'. To keep today's behaviour, set ref_resolution: 'physical'."
    ) }}
  {%- elif mode not in ['env_view', 'physical', 'hybrid'] -%}
    {{ exceptions.raise_compiler_error(
      "dbt-virtual: unknown ref_resolution '" ~ mode ~ "'. Supported values: 'env_view' (default), 'physical', 'hybrid'."
    ) }}
  {%- endif -%}
  {%- if not execute -%}
    {{ return(raw_rel) }}
  {%- endif -%}

  {%- set phys_schema = cfg.get('physical_schema') -%}
  {%- set phys_schemas = dbt_virtual.physical_schemas() -%}

  {#- Only fingerprint-shaped suffixes identify virtual tables; arbitrary names may contain `__`. -#}
  {%- set identifier_parts = raw_rel.identifier.rsplit('__', 1) -%}
  {%- set fingerprint = identifier_parts[-1] -%}
  {%- set suffix_check = namespace(valid=identifier_parts | length == 2 and fingerprint | length >= 8 and fingerprint | length <= 64) -%}
  {%- if suffix_check.valid -%}
    {%- for char in fingerprint -%}
      {%- if char not in '0123456789abcdef' -%}
        {%- set suffix_check.valid = false -%}
      {%- endif -%}
    {%- endfor -%}
  {%- endif -%}
  {%- set virtual_relation = namespace(
    valid=suffix_check.valid,
    logical_name=(identifier_parts[0] if suffix_check.valid else '')
  ) -%}
  {#- physical_version may be an explicit non-hex suffix; only trust it when a manifest node declares it. -#}
  {%- if raw_rel.schema in phys_schemas and not virtual_relation.valid and graph is defined and graph.nodes is defined -%}
    {%- for candidate in graph.nodes.values() -%}
      {%- if dbt_virtual.is_virtual_node(candidate) -%}
        {%- set candidate_cfg = dbt_virtual.node_attr(candidate, 'config', {}) -%}
        {%- set candidate_mat = dbt_virtual.node_attr(candidate_cfg, 'materialized', 'view') -%}
        {%- set pinned_version = dbt_virtual.node_attr(candidate_cfg, 'physical_version', none) -%}
        {%- set candidate_name = dbt_virtual.node_attr(candidate, 'name', '') -%}
        {%- if candidate_mat in ['table', 'incremental'] and pinned_version is not none and raw_rel.identifier == candidate_name ~ '__' ~ pinned_version -%}
          {%- set virtual_relation.valid = true -%}
          {%- set virtual_relation.logical_name = candidate_name -%}
        {%- endif -%}
      {%- endif -%}
    {%- endfor -%}
  {%- endif -%}
  {%- if raw_rel.schema in phys_schemas and virtual_relation.valid -%}
    {%- set logical_name = virtual_relation.logical_name -%}
    {%- set ref_node = dbt_virtual.virtual_node_by_name(logical_name) -%}
    {%- set ref_env_schema = dbt_virtual.env_schema_for(none, dbt_virtual.node_schema_key(ref_node)) -%}
    {%- set deferred_rel = dbt_virtual.deferred_parent_relation(ref_node, raw_rel, logical_name) -%}
    {%- if deferred_rel is not none -%}
      {{ return(deferred_rel) }}
    {%- endif -%}
    {%- if mode == 'env_view' -%}
      {{ return(api.Relation.create(
        database=raw_rel.database,
        schema=ref_env_schema,
        identifier=logical_name,
        type='view'
      )) }}
    {%- elif mode == 'hybrid' -%}
      {%- set caller_cfg = dbt_virtual.node_attr(model, 'config', {}) if model is defined else {} -%}
      {%- set caller_mat = dbt_virtual.node_attr(caller_cfg, 'materialized', 'view') -%}
      {%- if caller_mat in ['table_function', 'function', 'virtual_function', 'procedure', 'view'] -%}
        {{ return(api.Relation.create(
          database=raw_rel.database,
          schema=ref_env_schema,
          identifier=logical_name,
          type='view'
        )) }}
      {%- endif -%}
    {%- endif -%}
  {%- endif -%}

  {{ return(raw_rel) }}
{%- endmacro %}


{% macro deferred_parent_relation(ref_node, raw_rel, logical_name) -%}
  {#- DECISION(deferred_parents_read_from_finished_tables)
      With `--defer`, where to read a virtual parent that this run does not build; none means "resolve it as
      usual", i.e. through this environment's view.
      `raw_rel` is the shared physical table of the version this project compiles to, when that table exists.
      Otherwise it is the table the `--state` manifest names, which can be an older version. dbt only looks
      whether the table exists, so this macro adds two checks:
      - this environment's view is used only when it points at that table, or at this environment's table of the
        same date window: it may still show an older version;
      - a table that no finished full build registered (being filled, left over, or `partial`) is not read, unless
        this environment's own view shows it. The relation of the `--state` manifest is used instead, or the model
        stops with an error.
      `env_placeholders_sql` maps what this returns back to the environment's view in promotable DDL. -#}
  {%- if ref_node is none or invocation_args_dict is not defined or not invocation_args_dict.get('defer') -%}
    {{ return(none) }}
  {%- endif -%}
  {#- `dbt compile` builds nothing, although every model is in its `selected_resources`. -#}
  {%- set compiling = flags.WHICH is defined and flags.WHICH == 'compile' -%}
  {%- if not compiling and (
    not selected_resources
    or dbt_virtual.node_attr(ref_node, 'unique_id') in selected_resources
    or logical_name in var('_dbt_virtual_reuse', {})
  ) -%}
    {{ return(none) }}
  {%- endif -%}
  {%- if (raw_rel.database | string | lower) != (dbt_virtual.active_database() | string | lower) -%}
    {#- Another project's table, named by the `--state` manifest: its registry is not ours to read. -#}
    {{ return(raw_rel) }}
  {%- endif -%}

  {%- set registry = dbt_virtual.deferral_registry(raw_rel.schema) -%}
  {%- if registry['pointers'].get(logical_name) in [raw_rel.identifier] + dbt_virtual.window_table_names(logical_name) -%}
    {{ return(none) }}
  {%- endif -%}
  {#- TECH_DEBT(deferred_view_parent_unprotected_from_gc) -#}
  {%- if raw_rel.identifier in registry['quality'] and registry['quality'][raw_rel.identifier] != 'partial' -%}
    {{ return(raw_rel) }}
  {%- endif -%}

  {%- set state_rel = dbt_virtual.node_attr(ref_node, 'defer_relation', none) -%}
  {%- if state_rel and (
    (state_rel['database'] | string | lower) != (raw_rel.database | string | lower)
    or state_rel['schema'] != raw_rel.schema
    or state_rel['alias'] == logical_name
    or registry['quality'].get(state_rel['alias'], 'partial') != 'partial'
  ) -%}
    {#- A versioned table in this registry's schema gets the same check as `raw_rel`. -#}
    {{ return(api.Relation.create(database=state_rel['database'], schema=state_rel['schema'], identifier=state_rel['alias'])) }}
  {%- endif -%}
  {%- if compiling -%}
    {#- The build may select this parent, or its table may be ready by then. -#}
    {{ return(none) }}
  {%- endif -%}
  {{ exceptions.raise_compiler_error(
    "dbt-virtual: cannot defer ref('" ~ logical_name ~ "'): no finished full build registered " ~ raw_rel
    ~ ", and --state names no other table for it. Another build may still be filling it. Select '" ~ logical_name
    ~ "' too, or retry once that build is done."
  ) }}
{%- endmacro %}


{% macro window_table_names(model_name) -%}
  {#- The names the CLI gives the table of the current code in a build over the date window of this run (`renamed` in
      fingerprint.py): shared between environments, and of this environment only. Empty without a window.
      DECISION(reuse_partial_tables_of_the_same_window) -#}
  {%- set window = var('_dbt_virtual_window', '') -%}
  {%- set fp = dbt_virtual.get_precomputed_fps().get(model_name) -%}
  {%- if window == '' or not fp -%}
    {{ return([]) }}
  {%- endif -%}
  {%- set env_name = dbt_virtual.get_current_env() -%}
  {%- set shared = local_md5(fp ~ ':' ~ window)[:12] -%}
  {#- `build` passes a fingerprint that has the window already, `dbt-virtual dbt` the plain one. -#}
  {{ return([
    model_name ~ '__' ~ shared,
    model_name ~ '__' ~ local_md5(shared ~ ':' ~ env_name)[:12],
    model_name ~ '__' ~ local_md5(fp ~ ':' ~ env_name)[:12]
  ]) }}
{%- endmacro %}


{% macro deferral_registry(phys_schema) -%}
  {#- `quality`: {physical table: latest build_quality} of the registered tables. `pointers`: {model: physical
      table} of this environment. A query per ref() would be a BigQuery job each, so the result is kept in `graph`,
      which dbt passes to every node. That is only a cache: where dbt does not share it, or when threads start
      together, the same rows are read again. -#}
  {%- set cache_key = '_dbt_virtual_deferral_' ~ phys_schema -%}
  {%- if cache_key in graph -%}
    {{ return(graph[cache_key]) }}
  {%- endif -%}
  {%- set registry = {'quality': {}, 'pointers': {}} -%}
  {%- set env_rel = adapter.get_relation(database=dbt_virtual.active_database(), schema=phys_schema, identifier='_environments') -%}
  {%- if env_rel is not none -%}
    {%- do registry.update({'quality': dbt_virtual.physical_table_quality(phys_schema)}) -%}
    {%- set env_name = dbt_virtual.get_current_env() -%}
    {%- set rows = run_query(
      "SELECT model_name, physical_identifier FROM " ~ dbt_virtual.registry_relation(phys_schema, '_environments')
      ~ " WHERE environment = '" ~ env_name ~ "' AND resource_type = 'model'"
    ) -%}
    {%- if rows -%}
      {%- for row in rows.rows -%}
        {%- do registry['pointers'].update({row[0]: row[1].split('.')[-1]}) -%}
      {%- endfor -%}
    {%- endif -%}
  {%- endif -%}
  {%- do graph.update({cache_key: registry}) -%}
  {{ return(registry) }}
{%- endmacro %}
