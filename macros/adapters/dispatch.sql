{% macro current_timestamp_sql() -%}
  {{ return(adapter.dispatch('current_timestamp_sql', 'dbt_virtual')()) }}
{%- endmacro %}

{% macro bigquery__current_timestamp_sql() -%}
  CURRENT_TIMESTAMP()
{%- endmacro %}

{% macro default__current_timestamp_sql() -%}
  CURRENT_TIMESTAMP
{%- endmacro %}


{% macro clone_table_sql(source_relation, target_relation) -%}
  {{ return(adapter.dispatch('clone_table_sql', 'dbt_virtual')(source_relation, target_relation)) }}
{%- endmacro %}

{% macro bigquery__clone_table_sql(source_relation, target_relation) -%}
  {%- set cfg = dbt_virtual.get_config() -%}
  {%- if cfg.get('use_ctas_for_clone', false) -%}
    CREATE TABLE IF NOT EXISTS {{ target_relation }} AS
    SELECT * FROM {{ source_relation }}
  {%- elif cfg.get('clone_chain_fallback', true) -%}
    {#- DECISION(bigquery_clone_chain_copy): BigQuery refuses a CLONE that would be the 4th in a chain
        ("Cannot have more than 3 chained clones or snapshots"). `clone_or_copy_table` avoids the chain
        up front; this is the backstop: on that error, make an independent COPY (a copy job, no bytes
        scanned, partitioning, clustering and options kept). Any other error is raised again. -#}
    BEGIN
      CREATE TABLE IF NOT EXISTS {{ target_relation }}
    CLONE {{ source_relation }};
    EXCEPTION WHEN ERROR THEN
      IF CONTAINS_SUBSTR(@@error.message, 'chained clones') THEN
        CREATE TABLE IF NOT EXISTS {{ target_relation }} COPY {{ source_relation }};
      ELSE
        RAISE USING MESSAGE = @@error.message;
      END IF;
    END
  {%- else -%}
    CREATE TABLE IF NOT EXISTS {{ target_relation }}
    CLONE {{ source_relation }}
  {%- endif -%}
{%- endmacro %}

{% macro snowflake__clone_table_sql(source_relation, target_relation) -%}
  {%- set cfg = dbt_virtual.get_config() -%}
  {%- if cfg.get('use_ctas_for_clone', false) or target.name == 'emulator' -%}
    CREATE TABLE IF NOT EXISTS {{ target_relation }} AS
    SELECT * FROM {{ source_relation }}
  {%- else -%}
    CREATE TABLE IF NOT EXISTS {{ target_relation }}
    CLONE {{ source_relation }}
  {%- endif -%}
{%- endmacro %}

{% macro databricks__clone_table_sql(source_relation, target_relation) -%}
  {%- set cfg = dbt_virtual.get_config() -%}
  {%- if cfg.get('use_ctas_for_clone', false) or target.name == 'emulator' -%}
    CREATE TABLE IF NOT EXISTS {{ target_relation }} AS
    SELECT * FROM {{ source_relation }}
  {%- else -%}
    CREATE TABLE IF NOT EXISTS {{ target_relation }}
    SHALLOW CLONE {{ source_relation }}
  {%- endif -%}
{%- endmacro %}

{% macro default__clone_table_sql(source_relation, target_relation) -%}
  CREATE TABLE IF NOT EXISTS {{ target_relation }} AS
  SELECT * FROM {{ source_relation }}
{%- endmacro %}


{% macro bigquery_max_clone_chain() -%}
  {#- BigQuery: "Cannot have more than 3 chained clones or snapshots". -#}
  {{ return(3) }}
{%- endmacro %}

{% macro clone_or_copy_table(source_relation, target_relation) -%}
  {#-
    Creates `target_relation` from `source_relation`: a zero-copy CLONE (bills only changed bytes),
    except on BigQuery when the new clone would be the 4th link of a chain (BigQuery refuses more than
    `bigquery_max_clone_chain()`), which happens when the source is itself a clone of a clone of a
    clone, e.g. the table a promote left in prod after several seeded deploys. Then it makes a
    `CREATE TABLE ... COPY` (a copy job, no bytes scanned, partitioning, clustering and options kept),
    which is independent: chain depth 0. If the depth cannot be read, CLONE and rely on the backstop
    in `bigquery__clone_table_sql`. Other adapters have no such limit and always use `clone_table_sql`.
  -#}
  {%- if target.type == 'bigquery' and not dbt_virtual.get_config().get('use_ctas_for_clone', false) and dbt_virtual.get_config().get('clone_chain_fallback', true) -%}
    {%- set depth = dbt_virtual.bigquery_clone_depth(source_relation) -%}
    {%- if depth is none -%}
      {{ log("dbt-virtual: clone chain depth of " ~ source_relation ~ " unknown; cloning (an over-long chain falls back to a copy).", info=True) }}
    {%- elif depth + 1 > dbt_virtual.bigquery_max_clone_chain() -%}
      {{ log("dbt-virtual: " ~ source_relation ~ " is " ~ depth ~ " clone(s) deep (BigQuery allows " ~ dbt_virtual.bigquery_max_clone_chain() ~ " chained); copying it to " ~ target_relation ~ " instead of cloning.", info=True) }}
      {%- do dbt_virtual.exec_sql_statement(dbt_virtual.bigquery__copy_table_sql(source_relation, target_relation)) -%}
      {{ return('copy') }}
    {%- else -%}
      {{ log("dbt-virtual: cloning " ~ source_relation ~ " (clone depth " ~ depth ~ " -> " ~ (depth + 1) ~ " of " ~ dbt_virtual.bigquery_max_clone_chain() ~ ").", info=True) }}
    {%- endif -%}
  {%- endif -%}
  {%- do dbt_virtual.exec_sql_statement(dbt_virtual.clone_table_sql(source_relation, target_relation)) -%}
  {{ return('clone') }}
{%- endmacro %}

{% macro bigquery_clone_depth(relation) -%}
  {#- Number of clones between `relation` and a regular table (0 = regular table), following
      INFORMATION_SCHEMA.TABLES `base_table_*`; `none` when it cannot be read. Stops at the limit. -#}
  {%- set state = {'depth': 0} -%}
  {%- set current = [relation.database, relation.schema, relation.identifier] -%}
  {%- for _ in range(dbt_virtual.bigquery_max_clone_chain()) -%}
    {%- set res = run_query(dbt_virtual.table_type_sql(current[0], current[1], current[2])) -%}
    {%- if res is none or (res.rows | length) == 0 -%}
      {{ return(none) }}
    {%- endif -%}
    {%- set row = res.rows[0] -%}
    {%- if (row[0] | string | upper) != 'CLONE' -%}
      {{ return(state['depth']) }}
    {%- endif -%}
    {%- do state.update({'depth': state['depth'] + 1}) -%}
    {%- if row[3] is none or row[2] is none -%}
      {{ return(none) }}
    {%- endif -%}
    {%- do current.clear() -%}
    {%- do current.extend([row[1] or relation.database, row[2], row[3]]) -%}
  {%- endfor -%}
  {{ return(state['depth']) }}
{%- endmacro %}

{% macro table_type_sql(database, schema, identifier) -%}
  SELECT table_type, base_table_catalog, base_table_schema, base_table_name FROM `{{ database }}`.`{{ schema }}`.INFORMATION_SCHEMA.TABLES WHERE table_name = '{{ identifier }}'
{%- endmacro %}

{% macro bigquery__copy_table_sql(source_relation, target_relation) -%}
  CREATE TABLE IF NOT EXISTS {{ target_relation }} COPY {{ source_relation }}
{%- endmacro %}


{% macro create_or_replace_view_sql(view_relation, physical_relation, node=none) -%}
  {#- `node` (optional) is the dbt node of the model; BigQuery puts its description and labels in the view's OPTIONS. -#}
  {{ return(adapter.dispatch('create_or_replace_view_sql', 'dbt_virtual')(view_relation, physical_relation, node)) }}
{%- endmacro %}

{% macro postgres__create_or_replace_view_sql(view_relation, physical_relation, node=none) -%}
  DROP VIEW IF EXISTS {{ view_relation }} CASCADE;
  CREATE VIEW {{ view_relation }} AS
  SELECT * FROM {{ physical_relation }}
{%- endmacro %}

{% macro bigquery__create_or_replace_view_sql(view_relation, physical_relation, node=none) -%}
  CREATE OR REPLACE VIEW {{ view_relation }}{{ dbt_virtual.bigquery_env_view_options(node) }} AS
  SELECT * FROM {{ physical_relation }}
{%- endmacro %}

{% macro default__create_or_replace_view_sql(view_relation, physical_relation, node=none) -%}
  CREATE OR REPLACE VIEW {{ view_relation }} AS
  SELECT * FROM {{ physical_relation }}
{%- endmacro %}


{% macro bigquery_env_view_options(node) -%}
  {#-
    ` OPTIONS(description=..., labels=[...])` for an env view, or ''. Mirrors dbt-bigquery's
    `get_common_options`: the description only when `persist_docs.relation` is on, `labels` always
    (and `labels_from_meta`). Metadata is not part of the fingerprint.
  -#}
  {%- if node is none -%}
    {{ return('') }}
  {%- endif -%}
  {%- set node_cfg = dbt_virtual.node_attr(node, 'config', {}) or {} -%}
  {%- set persist = dbt_virtual.node_attr(node_cfg, 'persist_docs', {}) -%}
  {%- set opts = [] -%}
  {%- set description = dbt_virtual.node_attr(node, 'description', '') -%}
  {%- if persist is mapping and persist.get('relation') and description -%}
    {%- do opts.append('description=' ~ dbt_virtual.sql_string_literal(description)) -%}
  {%- endif -%}
  {%- set labels = dbt_virtual.node_attr(node_cfg, 'labels', {}) or {} -%}
  {%- if dbt_virtual.node_attr(node_cfg, 'labels_from_meta', false) -%}
    {%- set merged = {} -%}
    {%- for meta_key, meta_val in (dbt_virtual.node_attr(node_cfg, 'meta', {}) or {}).items() -%}
      {%- do merged.update({meta_key: meta_val}) -%}
    {%- endfor -%}
    {%- do merged.update(labels) -%}
    {%- set labels = merged -%}
  {%- endif -%}
  {%- if labels -%}
    {%- set pairs = [] -%}
    {%- for label_key, label_val in labels.items() -%}
      {%- do pairs.append('(' ~ dbt_virtual.sql_string_literal(label_key) ~ ', ' ~ dbt_virtual.sql_string_literal(label_val) ~ ')') -%}
    {%- endfor -%}
    {%- do opts.append('labels=[' ~ (pairs | join(', ')) ~ ']') -%}
  {%- endif -%}
  {%- if (opts | length) == 0 -%}
    {{ return('') }}
  {%- endif -%}
  {{ return(' OPTIONS(' ~ (opts | join(', ')) ~ ')') }}
{%- endmacro %}


{% macro env_view_column_docs(node) -%}
  {#- `{column: {name, description}}` to persist on an env view: only with `persist_docs.columns`. -#}
  {%- set described = {} -%}
  {%- if node is not none -%}
    {%- set node_cfg = dbt_virtual.node_attr(node, 'config', {}) or {} -%}
    {%- set persist = dbt_virtual.node_attr(node_cfg, 'persist_docs', {}) -%}
    {%- if persist is mapping and persist.get('columns') -%}
      {%- for col_name, col in (dbt_virtual.node_attr(node, 'columns', {}) or {}).items() -%}
        {%- set col_description = dbt_virtual.node_attr(col, 'description', '') -%}
        {%- if col_description -%}
          {%- do described.update({col_name: {'name': col_name, 'description': col_description}}) -%}
        {%- endif -%}
      {%- endfor -%}
    {%- endif -%}
  {%- endif -%}
  {{ return(described) }}
{%- endmacro %}


{% macro apply_env_view_metadata(view_relation, node) -%}
  {#- Metadata that `CREATE VIEW` cannot carry. BigQuery: column descriptions, set the way
      dbt-bigquery's own view materialization does (`adapter.update_columns`). -#}
  {{ return(adapter.dispatch('apply_env_view_metadata', 'dbt_virtual')(view_relation, node)) }}
{%- endmacro %}

{% macro default__apply_env_view_metadata(view_relation, node) -%}
{%- endmacro %}

{% macro bigquery__apply_env_view_metadata(view_relation, node) -%}
  {%- if node is none -%}
    {{ return('') }}
  {%- endif -%}
  {%- set described = dbt_virtual.env_view_column_docs(node) -%}
  {%- if described -%}
    {%- do adapter.update_columns(view_relation, described) -%}
  {%- endif -%}
{%- endmacro %}


{% macro authorize_env_dataset(database, env_schema, physical_schema) -%}
  {#- Lets the views of `env_schema` read `physical_schema` without granting readers access to it. -#}
  {{ return(adapter.dispatch('authorize_env_dataset', 'dbt_virtual')(database, env_schema, physical_schema)) }}
{%- endmacro %}

{% macro default__authorize_env_dataset(database, env_schema, physical_schema) -%}
  {{ log("dbt-virtual: authorize_env_views is a BigQuery feature; ignoring it on " ~ target.type ~ ".", info=False) }}
{%- endmacro %}

{% macro bigquery__authorize_env_dataset(database, env_schema, physical_schema) -%}
  {#- ONE authorized-dataset entry (`targetTypes: [VIEWS]`) on the physical dataset covers every
      current and future view of the env dataset. `adapter.grant_access_to` reads the dataset and
      only calls `update_dataset` when the entry is missing (dbt-bigquery 1.12 impl.py), and
      serializes the update behind a lock. -#}
  {%- if env_schema != physical_schema -%}
    {%- do adapter.grant_access_to(
      {'dataset': {'projectId': database, 'datasetId': env_schema}, 'targetTypes': ['VIEWS']},
      'dataset',
      none,
      {'project': database, 'dataset': physical_schema}
    ) -%}
  {%- endif -%}
{%- endmacro %}


{% macro create_schema_if_not_exists_sql(schema_name, location=none) -%}
  {{ return(adapter.dispatch('create_schema_if_not_exists_sql', 'dbt_virtual')(schema_name, location)) }}
{%- endmacro %}

{% macro bigquery__create_schema_if_not_exists_sql(schema_name, location=none) -%}
  {#- `location` pins the dataset to a BigQuery location; dbt-bigquery's own `create schema` leaves
      it to the job's location. -#}
  CREATE SCHEMA IF NOT EXISTS `{{ dbt_virtual.active_database() }}`.`{{ schema_name }}`{{ " OPTIONS (location = '" ~ location ~ "')" if location is not none else "" }}
{%- endmacro %}

{% macro snowflake__create_schema_if_not_exists_sql(schema_name, location=none) -%}
  CREATE SCHEMA IF NOT EXISTS {{ schema_name }}
{%- endmacro %}

{% macro default__create_schema_if_not_exists_sql(schema_name, location=none) -%}
  CREATE SCHEMA IF NOT EXISTS {{ schema_name }}
{%- endmacro %}


{% macro drop_schema_cascade_sql(schema_name) -%}
  {{ return(adapter.dispatch('drop_schema_cascade_sql', 'dbt_virtual')(schema_name)) }}
{%- endmacro %}

{% macro bigquery__drop_schema_cascade_sql(schema_name) -%}
  DROP SCHEMA IF EXISTS `{{ dbt_virtual.active_database() }}`.`{{ schema_name }}` CASCADE
{%- endmacro %}

{% macro snowflake__drop_schema_cascade_sql(schema_name) -%}
  DROP SCHEMA IF EXISTS {{ schema_name }} CASCADE
{%- endmacro %}

{% macro default__drop_schema_cascade_sql(schema_name) -%}
  DROP SCHEMA IF EXISTS {{ schema_name }} CASCADE
{%- endmacro %}


{% macro qualify_schema(database, physical_schema) -%}
  {#- `<database>.<schema>` when `database` is not the connection's own database, else `<schema>`. -#}
  {%- if database and (database | string | lower) != (target.database | string | lower) -%}
    {{ return(database ~ '.' ~ physical_schema) }}
  {%- endif -%}
  {{ return(physical_schema) }}
{%- endmacro %}


{% macro registry_relation(physical_schema, table_name, database=none) -%}
  {#- `database`: the registry's project/catalog; default the current environment's location. -#}
  {{ return(adapter.dispatch('registry_relation', 'dbt_virtual')(physical_schema, table_name, database or dbt_virtual.active_database())) }}
{%- endmacro %}

{% macro bigquery__registry_relation(physical_schema, table_name, database=none) -%}
  `{{ database }}`.`{{ physical_schema }}`.{{ table_name }}
{%- endmacro %}

{% macro snowflake__registry_relation(physical_schema, table_name, database=none) -%}
  {{ dbt_virtual.qualify_schema(database, physical_schema) }}.{{ table_name }}
{%- endmacro %}

{% macro default__registry_relation(physical_schema, table_name, database=none) -%}
  {{ dbt_virtual.qualify_schema(database, physical_schema) }}.{{ table_name }}
{%- endmacro %}


{% macro ensure_registry_tables_sql(physical_schema, database=none) -%}
  {{ return(adapter.dispatch('ensure_registry_tables_sql', 'dbt_virtual')(physical_schema, database or dbt_virtual.active_database())) }}
{%- endmacro %}

{% macro bigquery__ensure_registry_tables_sql(physical_schema, database=none) -%}
  CREATE SCHEMA IF NOT EXISTS `{{ database }}`.`{{ physical_schema }}`;

  CREATE TABLE IF NOT EXISTS `{{ database }}`.`{{ physical_schema }}`._environments (
    environment STRING NOT NULL,
    model_name STRING NOT NULL,
    resource_type STRING NOT NULL,
    fingerprint STRING NOT NULL,
    physical_identifier STRING NOT NULL,
    release_id STRING,
    updated_at TIMESTAMP NOT NULL,
    schema_key STRING,
    build_quality STRING
  )
  CLUSTER BY environment, model_name;

  CREATE TABLE IF NOT EXISTS `{{ database }}`.`{{ physical_schema }}`._releases (
    release_id STRING NOT NULL,
    source_environment STRING NOT NULL,
    target_environment STRING,
    model_name STRING NOT NULL,
    resource_type STRING NOT NULL,
    dependency_tier INT64 NOT NULL,
    fingerprint STRING NOT NULL,
    physical_identifier STRING NOT NULL,
    routine_ddl_template STRING,
    status STRING NOT NULL,
    created_at TIMESTAMP NOT NULL,
    promoted_at TIMESTAMP,
    rolled_back_at TIMESTAMP,
    schema_key STRING,
    build_quality STRING,
    sealed_at TIMESTAMP
  )
  PARTITION BY DATE(created_at)
  CLUSTER BY release_id, status;

  CREATE TABLE IF NOT EXISTS `{{ database }}`.`{{ physical_schema }}`._locks (
    environment STRING NOT NULL,
    owner STRING NOT NULL,
    acquired_at TIMESTAMP NOT NULL,
    expires_at TIMESTAMP NOT NULL
  );

  CREATE TABLE IF NOT EXISTS `{{ database }}`.`{{ physical_schema }}`._intervals (
    model_name STRING NOT NULL,
    fingerprint STRING NOT NULL,
    physical_identifier STRING NOT NULL,
    start_ts STRING NOT NULL,
    end_ts STRING NOT NULL,
    recorded_at TIMESTAMP NOT NULL,
    origin STRING,
    table_created_at STRING,
    run_id STRING
  )
  CLUSTER BY model_name, fingerprint;
{%- endmacro %}

{% macro snowflake__ensure_registry_tables_sql(physical_schema, database=none) -%}
  CREATE SCHEMA IF NOT EXISTS {{ dbt_virtual.qualify_schema(database, physical_schema) }};

  CREATE TABLE IF NOT EXISTS {{ dbt_virtual.qualify_schema(database, physical_schema) }}._environments (
    environment VARCHAR NOT NULL,
    model_name VARCHAR NOT NULL,
    resource_type VARCHAR NOT NULL,
    fingerprint VARCHAR NOT NULL,
    physical_identifier VARCHAR NOT NULL,
    release_id VARCHAR,
    updated_at TIMESTAMP NOT NULL,
    schema_key VARCHAR,
    build_quality VARCHAR
  );

  CREATE TABLE IF NOT EXISTS {{ dbt_virtual.qualify_schema(database, physical_schema) }}._releases (
    release_id VARCHAR NOT NULL,
    source_environment VARCHAR NOT NULL,
    target_environment VARCHAR,
    model_name VARCHAR NOT NULL,
    resource_type VARCHAR NOT NULL,
    dependency_tier INTEGER NOT NULL,
    fingerprint VARCHAR NOT NULL,
    physical_identifier VARCHAR NOT NULL,
    routine_ddl_template VARCHAR,
    status VARCHAR NOT NULL,
    created_at TIMESTAMP NOT NULL,
    promoted_at TIMESTAMP,
    rolled_back_at TIMESTAMP,
    schema_key VARCHAR,
    build_quality VARCHAR,
    sealed_at TIMESTAMP
  );

  CREATE TABLE IF NOT EXISTS {{ dbt_virtual.qualify_schema(database, physical_schema) }}._locks (
    environment VARCHAR NOT NULL,
    owner VARCHAR NOT NULL,
    acquired_at TIMESTAMP NOT NULL,
    expires_at TIMESTAMP NOT NULL
  );

  CREATE TABLE IF NOT EXISTS {{ dbt_virtual.qualify_schema(database, physical_schema) }}._intervals (
    model_name VARCHAR NOT NULL,
    fingerprint VARCHAR NOT NULL,
    physical_identifier VARCHAR NOT NULL,
    start_ts VARCHAR NOT NULL,
    end_ts VARCHAR NOT NULL,
    recorded_at TIMESTAMP NOT NULL,
    origin VARCHAR,
    table_created_at VARCHAR,
    run_id VARCHAR
  );
{%- endmacro %}

{% macro default__ensure_registry_tables_sql(physical_schema, database=none) -%}
  CREATE SCHEMA IF NOT EXISTS {{ dbt_virtual.qualify_schema(database, physical_schema) }};

  CREATE TABLE IF NOT EXISTS {{ dbt_virtual.qualify_schema(database, physical_schema) }}._environments (
    environment VARCHAR,
    model_name VARCHAR,
    resource_type VARCHAR,
    fingerprint VARCHAR,
    physical_identifier VARCHAR,
    release_id VARCHAR,
    updated_at TIMESTAMP,
    schema_key VARCHAR,
    build_quality VARCHAR
  );

  CREATE TABLE IF NOT EXISTS {{ dbt_virtual.qualify_schema(database, physical_schema) }}._releases (
    release_id VARCHAR,
    source_environment VARCHAR,
    target_environment VARCHAR,
    model_name VARCHAR,
    resource_type VARCHAR,
    dependency_tier INTEGER,
    fingerprint VARCHAR,
    physical_identifier VARCHAR,
    routine_ddl_template VARCHAR,
    status VARCHAR,
    created_at TIMESTAMP,
    promoted_at TIMESTAMP,
    rolled_back_at TIMESTAMP,
    schema_key VARCHAR,
    build_quality VARCHAR,
    sealed_at TIMESTAMP
  );

  CREATE TABLE IF NOT EXISTS {{ dbt_virtual.qualify_schema(database, physical_schema) }}._locks (
    environment VARCHAR,
    owner VARCHAR,
    acquired_at TIMESTAMP,
    expires_at TIMESTAMP
  );
  {%- set locks_key_sql = dbt_virtual.locks_unique_index_sql(dbt_virtual.qualify_schema(database, physical_schema) ~ '._locks') | trim %}
  {%- if locks_key_sql != '' %}

  {{ locks_key_sql }};
  {%- endif %}

  CREATE TABLE IF NOT EXISTS {{ dbt_virtual.qualify_schema(database, physical_schema) }}._intervals (
    model_name VARCHAR,
    fingerprint VARCHAR,
    physical_identifier VARCHAR,
    start_ts VARCHAR,
    end_ts VARCHAR,
    recorded_at TIMESTAMP,
    origin VARCHAR,
    table_created_at VARCHAR,
    run_id VARCHAR
  );
{%- endmacro %}


{% macro registry_migrations_sql(physical_schema, database=none) -%}
  {{ return(adapter.dispatch('registry_migrations_sql', 'dbt_virtual')(physical_schema, database)) }}
{%- endmacro %}

{% macro bigquery__registry_migrations_sql(physical_schema, database=none) -%}
  ALTER TABLE {{ dbt_virtual.registry_relation(physical_schema, '_environments', database) }} ADD COLUMN IF NOT EXISTS schema_key STRING;
  ALTER TABLE {{ dbt_virtual.registry_relation(physical_schema, '_releases', database) }} ADD COLUMN IF NOT EXISTS schema_key STRING;
  ALTER TABLE {{ dbt_virtual.registry_relation(physical_schema, '_environments', database) }} ADD COLUMN IF NOT EXISTS build_quality STRING;
  ALTER TABLE {{ dbt_virtual.registry_relation(physical_schema, '_releases', database) }} ADD COLUMN IF NOT EXISTS build_quality STRING;
  {#- A registry from before `_intervals` existed gets the table first. Only then: the BigQuery emulator
      forgets added columns after a `CREATE TABLE IF NOT EXISTS` of a table that is there. -#}
  {%- if adapter.get_relation(database=database or dbt_virtual.active_database(), schema=physical_schema, identifier='_intervals') is none %}
  CREATE TABLE IF NOT EXISTS {{ dbt_virtual.registry_relation(physical_schema, '_intervals', database) }} (
    model_name STRING, fingerprint STRING, physical_identifier STRING, start_ts STRING, end_ts STRING, recorded_at TIMESTAMP
  );
  {%- endif %}
  ALTER TABLE {{ dbt_virtual.registry_relation(physical_schema, '_intervals', database) }} ADD COLUMN IF NOT EXISTS origin STRING;
  ALTER TABLE {{ dbt_virtual.registry_relation(physical_schema, '_intervals', database) }} ADD COLUMN IF NOT EXISTS table_created_at STRING;
  ALTER TABLE {{ dbt_virtual.registry_relation(physical_schema, '_intervals', database) }} ADD COLUMN IF NOT EXISTS run_id STRING;
  ALTER TABLE {{ dbt_virtual.registry_relation(physical_schema, '_releases', database) }} ADD COLUMN IF NOT EXISTS sealed_at TIMESTAMP
{%- endmacro %}

{% macro default__registry_migrations_sql(physical_schema, database=none) -%}
  ALTER TABLE {{ dbt_virtual.registry_relation(physical_schema, '_environments', database) }} ADD COLUMN IF NOT EXISTS schema_key VARCHAR;
  ALTER TABLE {{ dbt_virtual.registry_relation(physical_schema, '_releases', database) }} ADD COLUMN IF NOT EXISTS schema_key VARCHAR;
  ALTER TABLE {{ dbt_virtual.registry_relation(physical_schema, '_environments', database) }} ADD COLUMN IF NOT EXISTS build_quality VARCHAR;
  ALTER TABLE {{ dbt_virtual.registry_relation(physical_schema, '_releases', database) }} ADD COLUMN IF NOT EXISTS build_quality VARCHAR;
  {#- A registry from before `_intervals` existed gets the table first. Only then: the BigQuery emulator
      forgets added columns after a `CREATE TABLE IF NOT EXISTS` of a table that is there. -#}
  {%- if adapter.get_relation(database=database or dbt_virtual.active_database(), schema=physical_schema, identifier='_intervals') is none %}
  CREATE TABLE IF NOT EXISTS {{ dbt_virtual.registry_relation(physical_schema, '_intervals', database) }} (
    model_name VARCHAR, fingerprint VARCHAR, physical_identifier VARCHAR, start_ts VARCHAR, end_ts VARCHAR, recorded_at TIMESTAMP
  );
  {%- endif %}
  ALTER TABLE {{ dbt_virtual.registry_relation(physical_schema, '_intervals', database) }} ADD COLUMN IF NOT EXISTS origin VARCHAR;
  ALTER TABLE {{ dbt_virtual.registry_relation(physical_schema, '_intervals', database) }} ADD COLUMN IF NOT EXISTS table_created_at VARCHAR;
  ALTER TABLE {{ dbt_virtual.registry_relation(physical_schema, '_intervals', database) }} ADD COLUMN IF NOT EXISTS run_id VARCHAR;
  ALTER TABLE {{ dbt_virtual.registry_relation(physical_schema, '_releases', database) }} ADD COLUMN IF NOT EXISTS sealed_at TIMESTAMP
{%- endmacro %}


{% macro locks_unique_index_sql(locks_rel) -%}
  {#- Unique index that makes `_locks(environment)` a key where the warehouse enforces it (DuckDB, PostgreSQL). -#}
  {{ return(adapter.dispatch('locks_unique_index_sql', 'dbt_virtual')(locks_rel)) }}
{%- endmacro %}

{% macro default__locks_unique_index_sql(locks_rel) -%}
{%- endmacro %}

{% macro duckdb__locks_unique_index_sql(locks_rel) -%}
  CREATE UNIQUE INDEX IF NOT EXISTS _locks_environment_uq ON {{ locks_rel }} (environment)
{%- endmacro %}

{% macro postgres__locks_unique_index_sql(locks_rel) -%}
  CREATE UNIQUE INDEX IF NOT EXISTS _locks_environment_uq ON {{ locks_rel }} (environment)
{%- endmacro %}


{% macro locks_unique_index_exists_sql(phys_schema) -%}
  {#- A query that returns a row when `_locks` has the unique index; empty text: no such index on this adapter. -#}
  {{ return(adapter.dispatch('locks_unique_index_exists_sql', 'dbt_virtual')(phys_schema)) }}
{%- endmacro %}

{% macro default__locks_unique_index_exists_sql(phys_schema) -%}
{%- endmacro %}

{% macro duckdb__locks_unique_index_exists_sql(phys_schema) -%}
  SELECT 1 FROM duckdb_indexes() WHERE index_name = '_locks_environment_uq' AND schema_name = '{{ phys_schema }}'
{%- endmacro %}

{% macro postgres__locks_unique_index_exists_sql(phys_schema) -%}
  SELECT 1 FROM pg_indexes WHERE indexname = '_locks_environment_uq' AND schemaname = '{{ phys_schema }}'
{%- endmacro %}


{% macro ensure_locks_unique_key(phys_schema, locks_rel) -%}
  {#- Upgrade of a registry created before the unique key (v0.1.0, v0.2.0): keep the latest lease per
      environment, then create the unique index. Runs only while the index is missing, i.e. once; two
      runners upgrading in the same instant may see one fail on the index DDL, and a retry succeeds. -#}
  {%- set exists_sql = dbt_virtual.locks_unique_index_exists_sql(phys_schema) | trim -%}
  {%- if exists_sql != '' -%}
    {%- set found = run_query(exists_sql) -%}
    {%- if not found or (found.rows | length) == 0 -%}
      {%- do dbt_virtual.exec_sql_statement(
        "DELETE FROM " ~ locks_rel ~ " WHERE EXISTS (SELECT 1 FROM " ~ locks_rel ~ " o WHERE o.environment = " ~ locks_rel ~ ".environment"
        ~ " AND (o.acquired_at > " ~ locks_rel ~ ".acquired_at OR (o.acquired_at = " ~ locks_rel ~ ".acquired_at AND o.owner > " ~ locks_rel ~ ".owner)))"
      ) -%}
      {%- do dbt_virtual.exec_sql_statement(dbt_virtual.locks_unique_index_sql(locks_rel)) -%}
    {%- endif -%}
  {%- endif -%}
{%- endmacro %}


{% macro lock_upsert_sql(locks_rel, keys, owner, ttl_minutes) -%}
  {#- The single conditional statement of `virtual_acquire_lock` and `acquire_build_leases`: writes (or
      refreshes) the lease of `owner` on each of `keys` (the `environment` column) unless another owner's
      lease on that key is live; an expired lease is taken over. -#}
  {{ return(adapter.dispatch('lock_upsert_sql', 'dbt_virtual')(locks_rel, keys, owner, ttl_minutes)) }}
{%- endmacro %}

{% macro default__lock_upsert_sql(locks_rel, keys, owner, ttl_minutes) -%}
  INSERT INTO {{ locks_rel }} AS l (environment, owner, acquired_at, expires_at)
  VALUES
  {%- for key in keys %}
    ({{ dbt_virtual.sql_string_literal(key) }}, {{ dbt_virtual.sql_string_literal(owner) }}, {{ dbt_virtual.current_timestamp_sql() }}, {{ dbt_virtual.timestamp_add_minutes_sql(ttl_minutes) }}){{ ',' if not loop.last }}
  {%- endfor %}
  ON CONFLICT (environment) DO UPDATE
    SET owner = EXCLUDED.owner, acquired_at = EXCLUDED.acquired_at, expires_at = EXCLUDED.expires_at
    WHERE l.owner = EXCLUDED.owner OR l.expires_at <= EXCLUDED.acquired_at
{%- endmacro %}

{% macro lock_merge_sql(locks_rel, keys, owner, ttl_minutes) -%}
  MERGE INTO {{ locks_rel }} AS t
  USING (
  {%- for key in keys %}
    {{ 'UNION ALL ' if not loop.first }}SELECT {{ dbt_virtual.sql_string_literal(key) }} AS environment, {{ dbt_virtual.sql_string_literal(owner) }} AS owner,
           {{ dbt_virtual.current_timestamp_sql() }} AS acquired_at,
           {{ dbt_virtual.timestamp_add_minutes_sql(ttl_minutes) }} AS expires_at
  {%- endfor %}
  ) AS s
  ON t.environment = s.environment
  WHEN MATCHED AND (t.owner = s.owner OR t.expires_at <= s.acquired_at) THEN
    UPDATE SET owner = s.owner, acquired_at = s.acquired_at, expires_at = s.expires_at
  WHEN NOT MATCHED THEN
    INSERT (environment, owner, acquired_at, expires_at)
    VALUES (s.environment, s.owner, s.acquired_at, s.expires_at)
{%- endmacro %}

{% macro bigquery__lock_upsert_sql(locks_rel, keys, owner, ttl_minutes) -%}
  {{ return(dbt_virtual.lock_merge_sql(locks_rel, keys, owner, ttl_minutes)) }}
{%- endmacro %}

{% macro snowflake__lock_upsert_sql(locks_rel, keys, owner, ttl_minutes) -%}
  {#- TECH_DEBT(snowflake_lock_not_constraint_enforced): no enforced key; relies on MERGE serialization. -#}
  {{ return(dbt_virtual.lock_merge_sql(locks_rel, keys, owner, ttl_minutes)) }}
{%- endmacro %}

{% macro databricks__lock_upsert_sql(locks_rel, keys, owner, ttl_minutes) -%}
  {{ return(dbt_virtual.lock_merge_sql(locks_rel, keys, owner, ttl_minutes)) }}
{%- endmacro %}


{% macro sql_nullable_literal(value) -%}
  {%- if value is none or value == '' -%}
    {{ return('NULL') }}
  {%- endif -%}
  {{ return(dbt_virtual.sql_string_literal(value)) }}
{%- endmacro %}


{% macro upsert_environment_pointer_sql(physical_schema, env_name, model_name, resource_type, fingerprint, physical_identifier, release_id, schema_key=none, database=none) -%}
  {{ return(adapter.dispatch('upsert_environment_pointer_sql', 'dbt_virtual')(physical_schema, env_name, model_name, resource_type, fingerprint, physical_identifier, release_id, schema_key, database)) }}
{%- endmacro %}

{% macro bigquery__upsert_environment_pointer_sql(physical_schema, env_name, model_name, resource_type, fingerprint, physical_identifier, release_id, schema_key=none, database=none) -%}
  MERGE {{ dbt_virtual.registry_relation(physical_schema, '_environments', database) }} AS T
  USING (
    SELECT
      '{{ env_name }}' AS environment,
      '{{ model_name }}' AS model_name,
      '{{ resource_type }}' AS resource_type,
      '{{ fingerprint }}' AS fingerprint,
      '{{ physical_identifier }}' AS physical_identifier,
      '{{ release_id }}' AS release_id,
      CURRENT_TIMESTAMP() AS updated_at,
      CAST({{ dbt_virtual.sql_nullable_literal(schema_key) }} AS STRING) AS schema_key
  ) AS S
  ON T.environment = S.environment AND T.model_name = S.model_name
  WHEN MATCHED THEN UPDATE SET
    resource_type = S.resource_type,
    fingerprint = S.fingerprint,
    physical_identifier = S.physical_identifier,
    release_id = S.release_id,
    updated_at = S.updated_at,
    schema_key = S.schema_key
  WHEN NOT MATCHED THEN INSERT (environment, model_name, resource_type, fingerprint, physical_identifier, release_id, updated_at, schema_key)
    VALUES (S.environment, S.model_name, S.resource_type, S.fingerprint, S.physical_identifier, S.release_id, S.updated_at, S.schema_key)
{%- endmacro %}

{% macro default__upsert_environment_pointer_sql(physical_schema, env_name, model_name, resource_type, fingerprint, physical_identifier, release_id, schema_key=none, database=none) -%}
  {#- Every non-BigQuery adapter: the one-row case of the multi-row macro, so single and batched writes share one statement shape per adapter. -#}
  {{ dbt_virtual.upsert_environment_pointers_sql(physical_schema, env_name, [{
    'name': model_name, 'resource_type': resource_type, 'fingerprint': fingerprint,
    'physical_identifier': physical_identifier, 'release_id': release_id, 'schema_key': schema_key
  }], database) }}
{%- endmacro %}


{% macro upsert_environment_pointers_sql(physical_schema, env_name, rows, database=none) -%}
  {#-
    DECISION(atomic_registry_upserts): multi-row form of `upsert_environment_pointer_sql`
    (also used for one row) for the builds, `virtual_sync_reused_views`, `virtual_promote` and `virtual_rollback` (all
    pass `build_quality`; only `adopt` uses the single-row macro, which writes none): ONE statement for N pointers of one
    environment, so the replace of a pointer is atomic on every adapter. `rows` are dicts with `name`,
    `resource_type`, `fingerprint`, `physical_identifier`, `release_id`, `schema_key` and, in all
    rows or in none, `build_quality`; names must be unique within `rows` (MERGE rejects a source
    that matches one target row twice).
    BigQuery, Snowflake, Databricks, DuckDB: MERGE on (environment, model_name); PostgreSQL: one
    statement with a data-modifying CTE (DELETE + INSERT, atomic, any server version); default:
    DELETE + INSERT that callers run in one transaction (`exec_ddl_dml`).
  -#}
  {{ return(adapter.dispatch('upsert_environment_pointers_sql', 'dbt_virtual')(physical_schema, env_name, rows, database)) }}
{%- endmacro %}

{% macro pointer_source_select_sql(env_name, rows, now_sql, null_type) -%}
  {#- Source rows of the pointer MERGE: one SELECT per row, joined with UNION ALL. -#}
  {%- for r in rows %}
  {{ 'UNION ALL ' if not loop.first else '' }}SELECT
    {{ dbt_virtual.sql_string_literal(env_name) }} AS environment,
    {{ dbt_virtual.sql_string_literal(r['name']) }} AS model_name,
    {{ dbt_virtual.sql_string_literal(r['resource_type']) }} AS resource_type,
    {{ dbt_virtual.sql_string_literal(r['fingerprint']) }} AS fingerprint,
    {{ dbt_virtual.sql_string_literal(r['physical_identifier']) }} AS physical_identifier,
    {{ dbt_virtual.sql_string_literal(r['release_id']) }} AS release_id,
    {{ now_sql }} AS updated_at,
    CAST({{ dbt_virtual.sql_nullable_literal(r['schema_key']) }} AS {{ null_type }}) AS schema_key{%- if 'build_quality' in rows[0] %},
    {{ dbt_virtual.sql_string_literal(r['build_quality']) }} AS build_quality{% endif %}
  {%- endfor %}
{%- endmacro %}

{% macro merge_environment_pointers_sql(physical_schema, env_name, rows, database, now_sql, null_type, merge_keyword='MERGE INTO') -%}
  {#- `MERGE INTO _environments` keyed on (environment, model_name) for adapters with ANSI MERGE. -#}
  {{ merge_keyword }} {{ dbt_virtual.registry_relation(physical_schema, '_environments', database) }} AS T
  USING (
    {{ dbt_virtual.pointer_source_select_sql(env_name, rows, now_sql, null_type) }}
  ) AS S
  ON T.environment = S.environment AND T.model_name = S.model_name
  WHEN MATCHED THEN UPDATE SET
    resource_type = S.resource_type,
    fingerprint = S.fingerprint,
    physical_identifier = S.physical_identifier,
    release_id = S.release_id,
    updated_at = S.updated_at,
    schema_key = S.schema_key{%- if 'build_quality' in rows[0] %},
    build_quality = S.build_quality{% endif %}
  WHEN NOT MATCHED THEN INSERT (environment, model_name, resource_type, fingerprint, physical_identifier, release_id, updated_at, schema_key{{ ', build_quality' if 'build_quality' in rows[0] else '' }})
    VALUES (S.environment, S.model_name, S.resource_type, S.fingerprint, S.physical_identifier, S.release_id, S.updated_at, S.schema_key{{ ', S.build_quality' if 'build_quality' in rows[0] else '' }})
{%- endmacro %}

{% macro bigquery__upsert_environment_pointers_sql(physical_schema, env_name, rows, database=none) -%}
  {{ dbt_virtual.merge_environment_pointers_sql(physical_schema, env_name, rows, database, 'CURRENT_TIMESTAMP()', 'STRING', 'MERGE') }}
{%- endmacro %}

{% macro snowflake__upsert_environment_pointers_sql(physical_schema, env_name, rows, database=none) -%}
  {{ dbt_virtual.merge_environment_pointers_sql(physical_schema, env_name, rows, database, 'CURRENT_TIMESTAMP()', 'VARCHAR') }}
{%- endmacro %}

{% macro databricks__upsert_environment_pointers_sql(physical_schema, env_name, rows, database=none) -%}
  {{ dbt_virtual.merge_environment_pointers_sql(physical_schema, env_name, rows, database, 'CURRENT_TIMESTAMP()', 'STRING') }}
{%- endmacro %}

{% macro duckdb__upsert_environment_pointers_sql(physical_schema, env_name, rows, database=none) -%}
  {#- MERGE INTO needs DuckDB 1.4.0 or newer. -#}
  {{ dbt_virtual.merge_environment_pointers_sql(physical_schema, env_name, rows, database, 'CURRENT_TIMESTAMP', 'VARCHAR') }}
{%- endmacro %}

{% macro postgres__upsert_environment_pointers_sql(physical_schema, env_name, rows, database=none) -%}
  {#- One statement, so the DELETE and the INSERT commit together. MERGE (PostgreSQL 15+) would need a version probe; this works on every version. -#}
  WITH replaced AS (
    DELETE FROM {{ dbt_virtual.registry_relation(physical_schema, '_environments', database) }}
    WHERE environment = {{ dbt_virtual.sql_string_literal(env_name) }}
      AND model_name IN ({% for r in rows %}{{ dbt_virtual.sql_string_literal(r['name']) }}{{ ', ' if not loop.last else '' }}{% endfor %})
    RETURNING 1
  )
  INSERT INTO {{ dbt_virtual.registry_relation(physical_schema, '_environments', database) }} (
    environment, model_name, resource_type, fingerprint, physical_identifier, release_id, updated_at, schema_key{{ ', build_quality' if 'build_quality' in rows[0] else '' }}
  ) VALUES
  {%- for r in rows %}
  ({{ dbt_virtual.sql_string_literal(env_name) }}, {{ dbt_virtual.sql_string_literal(r['name']) }}, {{ dbt_virtual.sql_string_literal(r['resource_type']) }}, {{ dbt_virtual.sql_string_literal(r['fingerprint']) }}, {{ dbt_virtual.sql_string_literal(r['physical_identifier']) }}, {{ dbt_virtual.sql_string_literal(r['release_id']) }}, CURRENT_TIMESTAMP, {{ dbt_virtual.sql_nullable_literal(r['schema_key']) }}{{ ', ' ~ dbt_virtual.sql_string_literal(r['build_quality']) if 'build_quality' in rows[0] else '' }}){{ ',' if not loop.last else '' }}
  {%- endfor %}
{%- endmacro %}

{% macro default__upsert_environment_pointers_sql(physical_schema, env_name, rows, database=none) -%}
  {#- Portable fallback: two statements; `exec_ddl_dml` runs them in one transaction. -#}
  DELETE FROM {{ dbt_virtual.registry_relation(physical_schema, '_environments', database) }}
  WHERE environment = {{ dbt_virtual.sql_string_literal(env_name) }}
    AND model_name IN ({% for r in rows %}{{ dbt_virtual.sql_string_literal(r['name']) }}{{ ', ' if not loop.last else '' }}{% endfor %});
  INSERT INTO {{ dbt_virtual.registry_relation(physical_schema, '_environments', database) }} (
    environment, model_name, resource_type, fingerprint, physical_identifier, release_id, updated_at, schema_key{{ ', build_quality' if 'build_quality' in rows[0] else '' }}
  ) VALUES
  {%- for r in rows %}
  ({{ dbt_virtual.sql_string_literal(env_name) }}, {{ dbt_virtual.sql_string_literal(r['name']) }}, {{ dbt_virtual.sql_string_literal(r['resource_type']) }}, {{ dbt_virtual.sql_string_literal(r['fingerprint']) }}, {{ dbt_virtual.sql_string_literal(r['physical_identifier']) }}, {{ dbt_virtual.sql_string_literal(r['release_id']) }}, CURRENT_TIMESTAMP, {{ dbt_virtual.sql_nullable_literal(r['schema_key']) }}{{ ', ' ~ dbt_virtual.sql_string_literal(r['build_quality']) if 'build_quality' in rows[0] else '' }}){{ ',' if not loop.last else '' }}
  {%- endfor %}
{%- endmacro %}


{% macro create_routine_ddl_sql(routine_type, target_relation_str, params_sig, returns_sig, body_sql) -%}
  {{ return(adapter.dispatch('create_routine_ddl_sql', 'dbt_virtual')(routine_type, target_relation_str, params_sig, returns_sig, body_sql)) }}
{%- endmacro %}

{% macro bigquery__create_routine_ddl_sql(routine_type, target_relation_str, params_sig, returns_sig, body_sql) -%}
  {%- if routine_type == 'function' -%}
CREATE OR REPLACE FUNCTION {{ target_relation_str }}({{ params_sig }})
RETURNS {{ returns_sig }}
AS (
{{ body_sql }}
)
  {%- elif routine_type == 'table_function' -%}
CREATE OR REPLACE TABLE FUNCTION {{ target_relation_str }}({{ params_sig }})
{%- if returns_sig %}
RETURNS {{ returns_sig }}
{%- endif %}
AS (
{{ body_sql }}
)
  {%- else -%}
CREATE OR REPLACE PROCEDURE {{ target_relation_str }}({{ params_sig }})
{{ body_sql }}
  {%- endif -%}
{%- endmacro %}

{% macro snowflake__create_routine_ddl_sql(routine_type, target_relation_str, params_sig, returns_sig, body_sql) -%}
  {%- if routine_type == 'function' -%}
CREATE OR REPLACE FUNCTION {{ target_relation_str }}({{ params_sig }})
RETURNS {{ returns_sig }}
AS $$
{{ body_sql }}
$$
  {%- elif routine_type == 'table_function' -%}
CREATE OR REPLACE FUNCTION {{ target_relation_str }}({{ params_sig }})
RETURNS {{ returns_sig if returns_sig else 'TABLE()' }}
AS $$
{{ body_sql }}
$$
  {%- else -%}
CREATE OR REPLACE PROCEDURE {{ target_relation_str }}({{ params_sig }})
RETURNS {{ returns_sig if returns_sig else 'VARCHAR' }}
LANGUAGE SQL
AS $$
{{ body_sql }}
$$
  {%- endif -%}
{%- endmacro %}

{% macro duckdb__create_routine_ddl_sql(routine_type, target_relation_str, params_sig, returns_sig, body_sql) -%}
  {%- if routine_type == 'function' -%}
CREATE OR REPLACE MACRO {{ target_relation_str }}({{ params_sig }}) AS ({{ body_sql }})
  {%- elif routine_type == 'table_function' -%}
CREATE OR REPLACE MACRO {{ target_relation_str }}({{ params_sig }}) AS TABLE ({{ body_sql }})
  {%- else -%}
-- DuckDB does not have SQL stored procedures; no-op
SELECT 1
  {%- endif -%}
{%- endmacro %}

{% macro default__create_routine_ddl_sql(routine_type, target_relation_str, params_sig, returns_sig, body_sql) -%}
  {%- if routine_type in ['function', 'table_function'] -%}
CREATE OR REPLACE FUNCTION {{ target_relation_str }}({{ params_sig }})
RETURNS {{ returns_sig if returns_sig else ' RECORD' }}
LANGUAGE SQL
AS $$
{{ body_sql }}
$$
  {%- else -%}
CREATE OR REPLACE PROCEDURE {{ target_relation_str }}({{ params_sig }})
LANGUAGE SQL
AS $$
{{ body_sql }}
$$
  {%- endif -%}
{%- endmacro %}


{% macro expired_environments_sql(physical_schema, expire_days) -%}
  {#- Environments whose newest `_environments.updated_at` is older than `expire_days` days. -#}
  {{ return(adapter.dispatch('expired_environments_sql', 'dbt_virtual')(physical_schema, expire_days)) }}
{%- endmacro %}

{% macro bigquery__expired_environments_sql(physical_schema, expire_days) -%}
  SELECT environment
  FROM {{ dbt_virtual.registry_relation(physical_schema, '_environments') }}
  GROUP BY environment
  HAVING MAX(updated_at) < TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL {{ expire_days | int }} DAY)
  ORDER BY environment
{%- endmacro %}

{% macro snowflake__expired_environments_sql(physical_schema, expire_days) -%}
  SELECT environment
  FROM {{ dbt_virtual.registry_relation(physical_schema, '_environments') }}
  GROUP BY environment
  HAVING MAX(updated_at) < DATEADD(day, -{{ expire_days | int }}, CURRENT_TIMESTAMP())
  ORDER BY environment
{%- endmacro %}

{% macro databricks__expired_environments_sql(physical_schema, expire_days) -%}
  SELECT environment
  FROM {{ dbt_virtual.registry_relation(physical_schema, '_environments') }}
  GROUP BY environment
  HAVING MAX(updated_at) < DATEADD(DAY, -{{ expire_days | int }}, CURRENT_TIMESTAMP())
  ORDER BY environment
{%- endmacro %}

{% macro default__expired_environments_sql(physical_schema, expire_days) -%}
  SELECT environment
  FROM {{ dbt_virtual.registry_relation(physical_schema, '_environments') }}
  GROUP BY environment
  HAVING MAX(updated_at) < CURRENT_TIMESTAMP - INTERVAL '{{ expire_days | int }} days'
  ORDER BY environment
{%- endmacro %}


{% macro find_orphan_tables_sql(physical_schema, retention_releases, retention_days) -%}
  {{ return(adapter.dispatch('find_orphan_tables_sql', 'dbt_virtual')(physical_schema, retention_releases, retention_days)) }}
{%- endmacro %}

{% macro bigquery__find_orphan_tables_sql(physical_schema, retention_releases, retention_days) -%}
  WITH protected_releases AS (
    -- The last N releases of EACH environment: ranking across all environments let busy PR
    -- candidates push prod's rollback targets out of retention.
    SELECT release_id
    FROM (
      SELECT
        release_id,
        COALESCE(MAX(target_environment), MAX(source_environment)) AS release_env,
        MAX(COALESCE(promoted_at, created_at)) AS release_ts
      FROM `{{ dbt_virtual.active_database() }}`.`{{ physical_schema }}`._releases
      WHERE status IN ('promoted', 'candidate', 'rolled_back')
      GROUP BY release_id
    )
    -- BigQuery rejects QUALIFY without WHERE, GROUP BY or HAVING.
    WHERE TRUE
    QUALIFY DENSE_RANK() OVER (PARTITION BY release_env ORDER BY release_ts DESC) <= {{ retention_releases }}
  ),
  protected_tables AS (
    SELECT SPLIT(physical_identifier, '.')[SAFE_OFFSET(1)] AS table_name
    FROM `{{ dbt_virtual.active_database() }}`.`{{ physical_schema }}`._environments
    WHERE resource_type = 'model'
    UNION DISTINCT
    SELECT SPLIT(r.physical_identifier, '.')[SAFE_OFFSET(1)] AS table_name
    FROM `{{ dbt_virtual.active_database() }}`.`{{ physical_schema }}`._releases AS r
    INNER JOIN protected_releases AS pr USING (release_id)
    WHERE r.resource_type = 'model'
  )
  SELECT t.table_name
  FROM `{{ dbt_virtual.active_database() }}`.`{{ physical_schema }}`.INFORMATION_SCHEMA.TABLES AS t
  LEFT JOIN protected_tables AS p ON t.table_name = p.table_name
  WHERE t.table_type IN ('BASE TABLE', 'CLONE', 'SNAPSHOT')
    AND REGEXP_CONTAINS(t.table_name, r'__[0-9a-f]{8,64}$')
    AND t.creation_time < TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL {{ retention_days }} DAY)
    AND p.table_name IS NULL
  ORDER BY t.table_name
{%- endmacro %}

{% macro snowflake__find_orphan_tables_sql(physical_schema, retention_releases, retention_days) -%}
  WITH protected_releases AS (
    SELECT release_id
    FROM (
      SELECT
        release_id,
        COALESCE(MAX(target_environment), MAX(source_environment)) AS release_env,
        MAX(COALESCE(promoted_at, created_at)) AS release_ts
      FROM {{ dbt_virtual.registry_relation(physical_schema, '_releases') }}
      WHERE status IN ('promoted', 'candidate', 'rolled_back')
      GROUP BY release_id
    )
    WHERE TRUE
    QUALIFY DENSE_RANK() OVER (PARTITION BY release_env ORDER BY release_ts DESC) <= {{ retention_releases }}
  ),
  protected_tables AS (
    SELECT LOWER(SPLIT_PART(physical_identifier, '.', 2)) AS table_name
    FROM {{ dbt_virtual.registry_relation(physical_schema, '_environments') }}
    WHERE resource_type = 'model'
    UNION
    SELECT LOWER(SPLIT_PART(r.physical_identifier, '.', 2)) AS table_name
    FROM {{ dbt_virtual.registry_relation(physical_schema, '_releases') }} AS r
    INNER JOIN protected_releases AS pr USING (release_id)
    WHERE r.resource_type = 'model'
  )
  SELECT LOWER(t.table_name) AS table_name
  FROM {{ dbt_virtual.active_database() }}.information_schema.tables AS t
  LEFT JOIN protected_tables AS p ON LOWER(t.table_name) = p.table_name
  WHERE UPPER(t.table_schema) = UPPER('{{ physical_schema }}')
    AND t.table_type = 'BASE TABLE'
    AND REGEXP_LIKE(LOWER(t.table_name), '.*__[0-9a-f]{8,64}$')
    AND t.created < DATEADD(day, -{{ retention_days }}, CURRENT_TIMESTAMP())
    AND p.table_name IS NULL
  ORDER BY 1
{%- endmacro %}

{% macro duckdb__find_orphan_tables_sql(physical_schema, retention_releases, retention_days) -%}
  {{ return(dbt_virtual.find_orphan_tables_with_suffix_sql(
    physical_schema,
    retention_releases,
    retention_days,
    "regexp_matches(LOWER(t.table_name), '__[0-9a-f]{8,64}$')"
  )) }}
{%- endmacro %}

{% macro postgres__find_orphan_tables_sql(physical_schema, retention_releases, retention_days) -%}
  {{ return(dbt_virtual.find_orphan_tables_with_suffix_sql(
    physical_schema,
    retention_releases,
    retention_days,
    "LOWER(t.table_name) ~ '__[0-9a-f]{8,64}$'"
  )) }}
{%- endmacro %}

{% macro databricks__find_orphan_tables_sql(physical_schema, retention_releases, retention_days) -%}
  {{ return(dbt_virtual.find_orphan_tables_with_suffix_sql(
    physical_schema,
    retention_releases,
    retention_days,
    "LOWER(t.table_name) RLIKE '__[0-9a-f]{8,64}$'"
  )) }}
{%- endmacro %}

{% macro find_orphan_tables_with_suffix_sql(physical_schema, retention_releases, retention_days, suffix_predicate) -%}
  WITH protected_releases AS (
    SELECT release_id
    FROM (
      SELECT release_id,
        DENSE_RANK() OVER (PARTITION BY release_env ORDER BY release_ts DESC) AS release_rank
      FROM (
        SELECT
          release_id,
          COALESCE(MAX(target_environment), MAX(source_environment)) AS release_env,
          MAX(COALESCE(promoted_at, created_at)) AS release_ts
        FROM {{ dbt_virtual.registry_relation(physical_schema, '_releases') }}
        WHERE status IN ('promoted', 'candidate', 'rolled_back')
        GROUP BY release_id
      ) AS release_times
    ) AS ranked_releases
    WHERE release_rank <= {{ retention_releases }}
  ),
  protected_tables AS (
    SELECT LOWER(REPLACE(physical_identifier, '{{ physical_schema }}.', '')) AS table_name
    FROM {{ dbt_virtual.registry_relation(physical_schema, '_environments') }}
    WHERE resource_type = 'model'
    UNION
    SELECT LOWER(REPLACE(r.physical_identifier, '{{ physical_schema }}.', '')) AS table_name
    FROM {{ dbt_virtual.registry_relation(physical_schema, '_releases') }} AS r
    INNER JOIN protected_releases AS pr USING (release_id)
    WHERE r.resource_type = 'model'
  )
  SELECT LOWER(t.table_name) AS table_name
  FROM information_schema.tables AS t
  LEFT JOIN protected_tables AS p ON LOWER(t.table_name) = p.table_name
  WHERE LOWER(t.table_schema) = LOWER('{{ physical_schema }}')
    {%- if (dbt_virtual.active_database() | string | lower) != (target.database | string | lower) %}
    AND LOWER(t.table_catalog) = LOWER('{{ dbt_virtual.active_database() }}')
    {%- endif %}
    AND t.table_type = 'BASE TABLE'
    AND {{ suffix_predicate }}
    AND {{ dbt_virtual.orphan_table_age_predicate_sql(physical_schema, retention_days) }}
    AND p.table_name IS NULL
  ORDER BY 1
{%- endmacro %}

{% macro orphan_table_age_predicate_sql(physical_schema, retention_days) -%}
  {{ return(adapter.dispatch('orphan_table_age_predicate_sql', 'dbt_virtual')(physical_schema, retention_days)) }}
{%- endmacro %}

{% macro duckdb__orphan_table_age_predicate_sql(physical_schema, retention_days) -%}
  {#- DuckDB has no portable creation timestamp for tables; require recorded release age, failing safe for untracked tables. -#}
  EXISTS (
    SELECT 1
    FROM {{ dbt_virtual.registry_relation(physical_schema, '_releases') }} AS age_r
    WHERE age_r.resource_type = 'model'
      AND LOWER(REPLACE(age_r.physical_identifier, '{{ physical_schema }}.', '')) = LOWER(t.table_name)
    GROUP BY LOWER(REPLACE(age_r.physical_identifier, '{{ physical_schema }}.', ''))
      HAVING MAX(age_r.created_at) < CURRENT_TIMESTAMP - INTERVAL '{{ retention_days }} days'
  )
{%- endmacro %}

{% macro postgres__orphan_table_age_predicate_sql(physical_schema, retention_days) -%}
  {#- PostgreSQL's portable catalogs omit table creation time; use release timestamps and retain untracked tables. -#}
  EXISTS (
    SELECT 1
    FROM {{ dbt_virtual.registry_relation(physical_schema, '_releases') }} AS age_r
    WHERE age_r.resource_type = 'model'
      AND LOWER(REPLACE(age_r.physical_identifier, '{{ physical_schema }}.', '')) = LOWER(t.table_name)
    GROUP BY LOWER(REPLACE(age_r.physical_identifier, '{{ physical_schema }}.', ''))
      HAVING MAX(age_r.created_at) < CURRENT_TIMESTAMP - INTERVAL '{{ retention_days }} days'
  )
{%- endmacro %}

{% macro default__orphan_table_age_predicate_sql(physical_schema, retention_days) -%}
  {#- dbt resolves `adapter.dispatch(...)` while parsing; without a default, every dbt command on
      BigQuery and Snowflake failed with "No macro named 'orphan_table_age_predicate_sql'". -#}
  {{ exceptions.raise_compiler_error("dbt-virtual gc: no table age predicate for adapter '" ~ target.type ~ "'.") }}
{%- endmacro %}

{% macro databricks__orphan_table_age_predicate_sql(physical_schema, retention_days) -%}
  t.created < DATEADD(DAY, -{{ retention_days }}, CURRENT_TIMESTAMP())
{%- endmacro %}

{% macro default__find_orphan_tables_sql(physical_schema, retention_releases, retention_days) -%}
  {{ exceptions.raise_compiler_error(
    "dbt-virtual gc is not supported for adapter '" ~ target.type
    ~ "': no safe fingerprint table matcher is configured."
  ) }}
{%- endmacro %}


{% macro drop_object_if_exists_sql(object_relation, resource_type='model') -%}
  {{ return(adapter.dispatch('drop_object_if_exists_sql', 'dbt_virtual')(object_relation, resource_type)) }}
{%- endmacro %}

{% macro bigquery__drop_object_if_exists_sql(object_relation, resource_type='model') -%}
  {%- if resource_type == 'table' -%}
    DROP TABLE IF EXISTS {{ object_relation }}
  {%- elif resource_type in ['model', 'view'] -%}
    DROP VIEW IF EXISTS {{ object_relation }}
  {%- elif resource_type == 'table_function' -%}
    DROP TABLE FUNCTION IF EXISTS {{ object_relation }}
  {%- elif resource_type == 'function' -%}
    DROP FUNCTION IF EXISTS {{ object_relation }}
  {%- elif resource_type == 'procedure' -%}
    DROP PROCEDURE IF EXISTS {{ object_relation }}
  {%- else -%}
    DROP VIEW IF EXISTS {{ object_relation }}
  {%- endif -%}
{%- endmacro %}

{% macro duckdb__drop_object_if_exists_sql(object_relation, resource_type='model') -%}
  {%- if resource_type == 'table' -%}
    DROP TABLE IF EXISTS {{ object_relation }}
  {%- elif resource_type in ['model', 'view'] -%}
    DROP VIEW IF EXISTS {{ object_relation }}
  {%- elif resource_type == 'table_function' -%}
    DROP MACRO TABLE IF EXISTS {{ object_relation }}
  {%- elif resource_type == 'function' -%}
    DROP MACRO IF EXISTS {{ object_relation }}
  {%- else -%}
    SELECT 1
  {%- endif -%}
{%- endmacro %}

{% macro default__drop_object_if_exists_sql(object_relation, resource_type='model') -%}
  {%- if resource_type == 'table' -%}
    DROP TABLE IF EXISTS {{ object_relation }} CASCADE
  {%- elif resource_type in ['model', 'view'] -%}
    DROP VIEW IF EXISTS {{ object_relation }} CASCADE
  {%- else -%}
    SELECT 1
  {%- endif -%}
{%- endmacro %}


{% macro timestamp_add_minutes_sql(minutes) -%}
  {{ return(adapter.dispatch('timestamp_add_minutes_sql', 'dbt_virtual')(minutes)) }}
{%- endmacro %}

{% macro bigquery__timestamp_add_minutes_sql(minutes) -%}
  TIMESTAMP_ADD(CURRENT_TIMESTAMP(), INTERVAL {{ minutes }} MINUTE)
{%- endmacro %}

{% macro snowflake__timestamp_add_minutes_sql(minutes) -%}
  DATEADD(minute, {{ minutes }}, CURRENT_TIMESTAMP)
{%- endmacro %}

{% macro default__timestamp_add_minutes_sql(minutes) -%}
  (CURRENT_TIMESTAMP + INTERVAL '{{ minutes }} minutes')
{%- endmacro %}


{% macro list_physical_tables_sql(physical_schema, database=none) -%}
  {{ return(adapter.dispatch('list_physical_tables_sql', 'dbt_virtual')(physical_schema, database or dbt_virtual.active_database())) }}
{%- endmacro %}

{% macro bigquery__list_physical_tables_sql(physical_schema, database=none) -%}
  SELECT table_name
  FROM `{{ database }}`.`{{ physical_schema }}`.INFORMATION_SCHEMA.TABLES
  WHERE table_type IN ('BASE TABLE', 'CLONE', 'SNAPSHOT')
    AND REGEXP_CONTAINS(table_name, r'__[0-9a-f]{8,64}$')
  ORDER BY table_name
{%- endmacro %}

{% macro default__list_physical_tables_sql(physical_schema, database=none) -%}
  SELECT table_name
  FROM information_schema.tables
  WHERE LOWER(table_schema) = LOWER('{{ physical_schema }}')
    {%- if (database | string | lower) != (target.database | string | lower) %}
    AND LOWER(table_catalog) = LOWER('{{ database }}')
    {%- endif %}
    AND table_type = 'BASE TABLE'
    AND table_name LIKE '%\_\_%' ESCAPE '\'
  ORDER BY table_name
{%- endmacro %}


{% macro env_schema_placeholder_sql(sql_text, env_schema) -%}
  {#- Swap only schema-qualified references (`env.x`, `` `env`.x ``, `"env".x`) for the
      promotion placeholder. A bare `replace()` also rewrote columns, other schemas and string
      literals that merely contain the env schema name (`staging_flag`, `raw_staging.events`). -#}
  {%- set pattern = '(?<![0-9A-Za-z_$])' ~ modules.re.escape(env_schema) ~ '(?=[`"]?\\.)' -%}
  {{ return(modules.re.sub(pattern, '__DBT_VIRTUAL_ENV_SCHEMA__', sql_text)) }}
{%- endmacro %}


{% macro env_placeholder_token(schema_key=none) -%}
  {%- if schema_key is none or schema_key == '' or schema_key == 'default' -%}
    {{ return('__DBT_VIRTUAL_ENV_SCHEMA__') }}
  {%- endif -%}
  {{ return('__DBT_VIRTUAL_ENV_SCHEMA_' ~ schema_key ~ '__') }}
{%- endmacro %}


{% macro env_placeholders_sql(sql_text, env_name=none) -%}
  {#- Replace references to virtual objects in `env_name`'s schemas with a placeholder naming the
      object's custom schema, so promotion can point each reference at the right schema of the
      target environment. A parent that `--defer` resolved to a table is mapped back too: the promoted object
      must read the target environment's own view of it. Several custom schemas may share one schema in `env_name` (e.g. a
      single-dataset staging), so this goes object by object, not schema by schema. -#}
  {%- set result = namespace(sql=sql_text) -%}
  {%- set deferring = invocation_args_dict is defined and invocation_args_dict.get('defer')
    and dbt_virtual.get_config().get('ref_resolution', 'env_view') != 'physical' -%}
  {%- if graph is defined and graph.nodes is defined -%}
    {%- for node in graph.nodes.values() -%}
      {%- if dbt_virtual.is_virtual_node(node) -%}
        {%- set key = dbt_virtual.node_schema_key(node) -%}
        {%- if deferring -%}
          {%- set result.sql = dbt_virtual.undefer_parent_sql(result.sql, node, dbt_virtual.env_placeholder_token(key)) -%}
        {%- endif -%}
        {%- set schema = dbt_virtual.env_schema_for(env_name, key) -%}
        {%- set ident = dbt_virtual.env_object_identifier(node) -%}
        {%- set pattern = '(?<![0-9A-Za-z_$])' ~ modules.re.escape(schema) ~ '(?=[`"]?\\.[`"]?' ~ modules.re.escape(ident) ~ '(?![0-9A-Za-z_$]))' -%}
        {%- set result.sql = modules.re.sub(pattern, dbt_virtual.env_placeholder_token(key), result.sql) -%}
      {%- endif -%}
    {%- endfor -%}
  {%- endif -%}
  {#- Other references qualified with the environment's default schema: previous behaviour. -#}
  {{ return(dbt_virtual.env_schema_placeholder_sql(result.sql, dbt_virtual.env_schema_for(env_name, none))) }}
{%- endmacro %}


{% macro undefer_parent_sql(sql_text, node, env_schema) -%}
  {#- Point references to the tables `deferred_parent_relation` can return for `node` at its view in `env_schema`.
      TECH_DEBT(promote_does_not_check_deferred_parents): nothing checks that the target has that view. -#}
  {%- set tables = [{
    'database': dbt_virtual.node_attr(node, 'database'),
    'schema': dbt_virtual.node_attr(node, 'schema'),
    'alias': dbt_virtual.node_attr(node, 'alias')
  }] -%}
  {%- if dbt_virtual.node_attr(node, 'defer_relation', none) -%}
    {%- do tables.append(dbt_virtual.node_attr(node, 'defer_relation')) -%}
  {%- endif -%}
  {%- set view = api.Relation.create(
    database=dbt_virtual.active_database(), schema=env_schema, identifier=dbt_virtual.env_object_identifier(node)
  ) | string -%}
  {%- set result = namespace(sql=sql_text) -%}
  {%- for table in tables if table['database'] and table['schema'] and table['alias'] -%}
    {%- set parts = [] -%}
    {%- for part in [table['database'], table['schema'], table['alias']] -%}
      {%- do parts.append('[`"]?' ~ modules.re.escape(part) ~ '[`"]?') -%}
    {%- endfor -%}
    {%- set result.sql = modules.re.sub('(?<![0-9A-Za-z_$`"-])' ~ parts | join('[.]') ~ '(?![0-9A-Za-z_$])', view, result.sql) -%}
  {%- endfor -%}
  {{ return(result.sql) }}
{%- endmacro %}


{% macro resolve_env_placeholders_sql(sql_text, env_name) -%}
  {%- set result = namespace(sql=sql_text) -%}
  {%- for key in modules.re.findall('__DBT_VIRTUAL_ENV_SCHEMA_([0-9A-Za-z_]+?)__(?![0-9A-Za-z])', sql_text) | unique -%}
    {%- set result.sql = result.sql | replace(dbt_virtual.env_placeholder_token(key), dbt_virtual.env_schema_for(env_name, key)) -%}
  {%- endfor -%}
  {{ return(result.sql | replace('__DBT_VIRTUAL_ENV_SCHEMA__', dbt_virtual.env_schema_for(env_name, none))) }}
{%- endmacro %}


{% macro sql_string_literal(value) -%}
  {{ return(adapter.dispatch('sql_string_literal', 'dbt_virtual')(value)) }}
{%- endmacro %}

{% macro bigquery__sql_string_literal(value) -%}
  {#- dbt-bigquery's `string_literal` is `'''value'''`, which breaks on regex backslashes
      (`r'\d+'`) and on bodies that end with a quote. Escape instead. -#}
  {{ return("'" ~ (value | string | replace('\\', '\\\\') | replace("'", "\\'") | replace('\n', '\\n') | replace('\r', '\\r')) ~ "'") }}
{%- endmacro %}

{% macro databricks__sql_string_literal(value) -%}
  {{ return(dbt_virtual.bigquery__sql_string_literal(value)) }}
{%- endmacro %}

{% macro snowflake__sql_string_literal(value) -%}
  {{ return("'" ~ (value | string | replace('\\', '\\\\') | replace("'", "''")) ~ "'") }}
{%- endmacro %}

{% macro default__sql_string_literal(value) -%}
  {{ return("'" ~ (value | string | replace("'", "''")) ~ "'") }}
{%- endmacro %}


{% macro row_count_sql(relation) -%}
  {{ return(adapter.dispatch('row_count_sql', 'dbt_virtual')(relation)) }}
{%- endmacro %}

{% macro bigquery__row_count_sql(relation) -%}
  {#- `COUNT(*)` fails on tables with `require_partition_filter = true`; table metadata does not. -#}
  SELECT row_count
  FROM `{{ relation.database }}`.`{{ relation.schema }}`.__TABLES__
  WHERE table_id = '{{ relation.identifier }}'
{%- endmacro %}

{% macro default__row_count_sql(relation) -%}
  SELECT COUNT(*) FROM {{ relation }}
{%- endmacro %}


{% macro validate_routine_exists_sql(env_schema, routine_name) -%}
  {{ return(adapter.dispatch('validate_routine_exists_sql', 'dbt_virtual')(env_schema, routine_name)) }}
{%- endmacro %}

{% macro bigquery__validate_routine_exists_sql(env_schema, routine_name) -%}
  SELECT routine_name
  FROM `{{ dbt_virtual.active_database() }}`.`{{ env_schema }}`.INFORMATION_SCHEMA.ROUTINES
  WHERE routine_name = '{{ routine_name }}'
  LIMIT 1
{%- endmacro %}

{% macro default__validate_routine_exists_sql(env_schema, routine_name) -%}
  SELECT '{{ routine_name }}' AS routine_name
{%- endmacro %}


{% macro routine_exists_sql(schema_name, routine_name) -%}
  {#- A query returning a row when the routine exists, used by `virtual_adopt`. The default returns
      an empty string: adopt then skips the routine with a log instead of guessing. -#}
  {{ return(adapter.dispatch('routine_exists_sql', 'dbt_virtual')(schema_name, routine_name)) }}
{%- endmacro %}

{% macro bigquery__routine_exists_sql(schema_name, routine_name) -%}
  SELECT 1 FROM `{{ dbt_virtual.active_database() }}`.`{{ schema_name }}`.INFORMATION_SCHEMA.ROUTINES
  WHERE routine_name = '{{ routine_name }}'
{%- endmacro %}

{% macro snowflake__routine_exists_sql(schema_name, routine_name) -%}
  SELECT 1 FROM {{ dbt_virtual.active_database() }}.INFORMATION_SCHEMA.FUNCTIONS
  WHERE UPPER(function_schema) = UPPER('{{ schema_name }}') AND UPPER(function_name) = UPPER('{{ routine_name }}')
  UNION ALL
  SELECT 1 FROM {{ dbt_virtual.active_database() }}.INFORMATION_SCHEMA.PROCEDURES
  WHERE UPPER(procedure_schema) = UPPER('{{ schema_name }}') AND UPPER(procedure_name) = UPPER('{{ routine_name }}')
{%- endmacro %}

{% macro duckdb__routine_exists_sql(schema_name, routine_name) -%}
  SELECT 1 FROM duckdb_functions()
  WHERE schema_name = '{{ schema_name }}' AND function_name = '{{ routine_name }}'
{%- endmacro %}

{% macro postgres__routine_exists_sql(schema_name, routine_name) -%}
  SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
  WHERE n.nspname = '{{ schema_name }}' AND p.proname = '{{ routine_name }}'
{%- endmacro %}

{% macro default__routine_exists_sql(schema_name, routine_name) -%}
  {{ return('') }}
{%- endmacro %}

{% macro warn_if_experimental_adapter() -%}
  {#-
    DECISION(databricks_experimental): Databricks is experimental. Its SQL is only checked as text by the
    macro harness and has never been executed. Log one warning per lifecycle operation
    (promote, rollback, init-env, incremental seeding) so nobody relies on it by accident.
  -#}
  {%- if execute and target.type == 'databricks' -%}
    {{ log("dbt-virtual WARNING: Databricks support is EXPERIMENTAL. The Databricks SQL is only checked as text in the macro harness and has never been executed against Databricks. Test in a throwaway catalog before relying on it (docs/decisions/20261105_databricks_experimental.md).", info=True) }}
  {%- endif -%}
{%- endmacro %}
