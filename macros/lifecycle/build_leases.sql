{#-
  DECISION(build_leases_per_physical_table): a build leases the incremental tables it is about to create.

  A physical table that exists but is in no registry row is either a leftover of a failed build (drop and
  re-seed it) or a table another build is still filling (never touch it): registry rows are only written in
  on-run-end. The lease tells the two apart. It is a row of `<physical_schema>._locks` whose `environment`
  is `table:<physical table>` and whose owner is `env:<environment>`, taken in on-run-start before anything
  is seeded and deleted in on-run-end after the registry rows are written. A killed build leaves its lease
  until `build_lease_minutes` pass; the next build of the SAME environment takes it over at once.
-#}

{% macro build_lease_minutes() -%}
  {#- `vars.dbt_virtual.build_lease_minutes` (default 120); 0 turns the leases off. -#}
  {{ return((dbt_virtual.get_config().get('build_lease_minutes', 120) or 0) | int) }}
{%- endmacro %}


{% macro build_lease_owner() -%}
  {{ return('env:' ~ dbt_virtual.get_current_env()) }}
{%- endmacro %}


{% macro build_lease_upsert_sql(locks_rel, keys, owner, ttl_minutes) -%}
  {#- `lock_upsert_sql` for several keys in one statement: writes or refreshes `owner`'s lease on each key
      unless another owner's lease on it is live. -#}
  {{ return(adapter.dispatch('build_lease_upsert_sql', 'dbt_virtual')(locks_rel, keys, owner, ttl_minutes)) }}
{%- endmacro %}

{% macro default__build_lease_upsert_sql(locks_rel, keys, owner, ttl_minutes) -%}
  INSERT INTO {{ locks_rel }} AS l (environment, owner, acquired_at, expires_at)
  VALUES
  {%- for key in keys %}
    ({{ dbt_virtual.sql_string_literal(key) }}, {{ dbt_virtual.sql_string_literal(owner) }}, {{ dbt_virtual.current_timestamp_sql() }}, {{ dbt_virtual.timestamp_add_minutes_sql(ttl_minutes) }}){{ ',' if not loop.last }}
  {%- endfor %}
  ON CONFLICT (environment) DO UPDATE
    SET owner = EXCLUDED.owner, acquired_at = EXCLUDED.acquired_at, expires_at = EXCLUDED.expires_at
    WHERE l.owner = EXCLUDED.owner OR l.expires_at <= EXCLUDED.acquired_at
{%- endmacro %}

{% macro build_lease_merge_sql(locks_rel, keys, owner, ttl_minutes) -%}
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

{% macro bigquery__build_lease_upsert_sql(locks_rel, keys, owner, ttl_minutes) -%}
  {{ return(dbt_virtual.build_lease_merge_sql(locks_rel, keys, owner, ttl_minutes)) }}
{%- endmacro %}

{% macro snowflake__build_lease_upsert_sql(locks_rel, keys, owner, ttl_minutes) -%}
  {#- TECH_DEBT(snowflake_lock_not_constraint_enforced): as `lock_upsert_sql`. -#}
  {{ return(dbt_virtual.build_lease_merge_sql(locks_rel, keys, owner, ttl_minutes)) }}
{%- endmacro %}

{% macro databricks__build_lease_upsert_sql(locks_rel, keys, owner, ttl_minutes) -%}
  {{ return(dbt_virtual.build_lease_merge_sql(locks_rel, keys, owner, ttl_minutes)) }}
{%- endmacro %}


{% macro acquire_build_leases(phys_schema, identifiers) -%}
  {#- Leases `identifiers` (physical table names in `phys_schema`) or stops the run, naming the other build.
      Same two steps as `virtual_acquire_lock`: one conditional write, then read the live leases back. -#}
  {%- set ttl = dbt_virtual.build_lease_minutes() -%}
  {%- if ttl <= 0 or (identifiers | length) == 0 -%}
    {{ return('') }}
  {%- endif -%}
  {%- set owner = dbt_virtual.build_lease_owner() -%}
  {%- set locks_rel = dbt_virtual.registry_relation(phys_schema, '_locks') -%}
  {%- set keys = [] -%}
  {%- set literals = [] -%}
  {%- for identifier in identifiers | unique | sort -%}
    {%- do keys.append('table:' ~ identifier) -%}
    {%- do literals.append(dbt_virtual.sql_string_literal('table:' ~ identifier)) -%}
  {%- endfor -%}
  {%- do dbt_virtual.ensure_locks_unique_key(phys_schema, locks_rel) -%}
  {%- if adapter.get_relation(database=dbt_virtual.active_database(), schema=phys_schema, identifier='_locks') is none -%}
    {#- Created earlier in this run, after dbt cached the schema: `delete_build_leases` looks it up. -#}
    {%- do adapter.cache_added(api.Relation.create(database=dbt_virtual.active_database(), schema=phys_schema, identifier='_locks', type='table')) -%}
  {%- endif -%}
  {%- do dbt_virtual.exec_sql_statement(dbt_virtual.build_lease_upsert_sql(locks_rel, keys, owner, ttl)) -%}
  {%- set held_query -%}
    SELECT environment, owner, expires_at
    FROM {{ locks_rel }}
    WHERE environment IN ({{ literals | join(', ') }})
      AND owner <> {{ dbt_virtual.sql_string_literal(owner) }}
      AND expires_at > {{ dbt_virtual.current_timestamp_sql() }}
    ORDER BY environment
  {%- endset -%}
  {%- set held = run_query(held_query) -%}
  {%- set conflicts = [] -%}
  {%- if held -%}
    {%- for row in held.rows -%}
      {%- do conflicts.append(row[0][6:] ~ " (" ~ row[1] ~ ", until " ~ row[2] ~ ")") -%}
    {%- endfor -%}
  {%- endif -%}
  {%- if (conflicts | length) > 0 -%}
    {%- do dbt_virtual.exec_sql_statement(
      "DELETE FROM " ~ locks_rel ~ " WHERE owner = " ~ dbt_virtual.sql_string_literal(owner)
      ~ " AND environment IN (" ~ (literals | join(', ')) ~ ")"
    ) -%}
    {{ exceptions.raise_compiler_error(
      "dbt-virtual: another build is creating the same physical table(s) in " ~ phys_schema ~ ": "
      ~ (conflicts | join(', ')) ~ ". Nothing was changed. Run again when it finishes: the table is then "
      ~ "reused. If that build was killed, its lease ends at the time shown (vars.dbt_virtual.build_lease_minutes)."
    ) }}
  {%- endif -%}
{%- endmacro %}


{% macro delete_build_leases(phys_schema, env_name) -%}
  {#- Deletes every table lease of `env_name` in `phys_schema`; no-op without a `_locks` table. -#}
  {%- if adapter.get_relation(database=dbt_virtual.active_database(), schema=phys_schema, identifier='_locks') is not none -%}
    {%- do dbt_virtual.exec_sql_statement(
      "DELETE FROM " ~ dbt_virtual.registry_relation(phys_schema, '_locks')
      ~ " WHERE owner = " ~ dbt_virtual.sql_string_literal('env:' ~ env_name)
      ~ " AND environment LIKE 'table:%'"
    ) -%}
  {%- endif -%}
{%- endmacro %}


{% macro release_build_leases(results) -%}
  {#- on-run-end: the registry rows are written, so the leases of this run are no longer needed. Runs that
      had no virtual incremental model took none and send no statement. -#}
  {%- if dbt_virtual.build_lease_minutes() <= 0 -%}
    {{ return('') }}
  {%- endif -%}
  {%- set schemas = [] -%}
  {%- for r in results -%}
    {%- set node = r.node -%}
    {%- if (dbt_virtual.node_attr(node, 'resource_type', '') | string) == 'model'
          and (dbt_virtual.node_attr(dbt_virtual.node_attr(node, 'config', {}), 'materialized', '') | string) == 'incremental'
          and dbt_virtual.is_virtual_node(node) -%}
      {%- set phys_schema = dbt_virtual.physical_schema_for_node(node) -%}
      {%- if phys_schema not in schemas -%}
        {%- do schemas.append(phys_schema) -%}
      {%- endif -%}
    {%- endif -%}
  {%- endfor -%}
  {%- for phys_schema in schemas -%}
    {%- do dbt_virtual.delete_build_leases(phys_schema, dbt_virtual.get_current_env()) -%}
  {%- endfor -%}
{%- endmacro %}
