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
    {%- if dbt_virtual.is_deferred_without_view(ref_node, raw_rel.database, ref_env_schema, logical_name) -%}
      {{ return(raw_rel) }}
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


{% macro is_deferred_without_view(ref_node, database, env_schema, logical_name) -%}
  {#- With `--defer`, true for a parent this run does not build and this environment has no view of. dbt
      defers a ref() only when the parent's relation is missing, and the relation of a virtual parent is the
      shared physical table: once any environment has built it, dbt resolves to that table. Its fingerprint
      is the one this project compiles to, so it is read directly instead of through a view nobody made. -#}
  {%- if ref_node is none or not selected_resources or invocation_args_dict is not defined or not invocation_args_dict.get('defer') -%}
    {{ return(false) }}
  {%- endif -%}
  {%- if dbt_virtual.node_attr(ref_node, 'unique_id') in selected_resources or logical_name in var('_dbt_virtual_reuse', {}) -%}
    {{ return(false) }}
  {%- endif -%}
  {{ return(adapter.get_relation(database=database, schema=env_schema, identifier=logical_name) is none) }}
{%- endmacro %}
