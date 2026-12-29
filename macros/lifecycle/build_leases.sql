{#-
  DECISION(build_leases_per_physical_table): a build leases the incremental tables it is about to create.

  A physical table that exists but is in no registry row is either a leftover of a failed build (drop and
  re-seed it) or a table another build is still filling (never touch it): a table gets its registry row when it
  is complete (in on-run-end, or after the model in `per_model` mode). The lease tells the two apart. It is a row of `<physical_schema>._locks` whose `environment`
  is `table:<physical table>` and whose owner is `env:<environment>`, taken in on-run-start before anything
  is seeded and deleted in on-run-end after the registry rows are written. A killed build leaves its lease
  until `build_lease_minutes` pass; the next build of the SAME environment takes it over at once.
-#}

{% macro build_lease_minutes() -%}
  {#- `vars.dbt_virtual.build_lease_minutes` (default 120); 0 turns the leases off. -#}
  {{ return((dbt_virtual.get_config().get('build_lease_minutes', 120) or 0) | int) }}
{%- endmacro %}


{% macro build_lease_owner(env_name) -%}
  {{ return('env:' ~ env_name) }}
{%- endmacro %}


{% macro acquire_build_leases(phys_schema, identifiers, leased_schemas=[]) -%}
  {#- Leases `identifiers` (physical table names in `phys_schema`) or stops the run, naming the other build
      (then it also releases what this run leased in `leased_schemas`).
      Same two steps as `virtual_acquire_lock`: one conditional write, then read the live leases back. -#}
  {%- set ttl = dbt_virtual.build_lease_minutes() -%}
  {%- set owner = dbt_virtual.build_lease_owner(dbt_virtual.get_current_env()) -%}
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
  {%- do dbt_virtual.exec_sql_statement(dbt_virtual.lock_upsert_sql(locks_rel, keys, owner, ttl)) -%}
  {%- set live_query -%}
    SELECT environment, owner, expires_at
    FROM {{ locks_rel }}
    WHERE environment IN ({{ literals | join(', ') }})
      AND expires_at > {{ dbt_virtual.current_timestamp_sql() }}
    ORDER BY environment
  {%- endset -%}
  {%- set live = run_query(live_query) -%}
  {%- set mine = [] -%}
  {%- set conflicts = [] -%}
  {%- if live -%}
    {%- for row in live.rows -%}
      {%- if row[1] == owner -%}
        {%- do mine.append(row[0]) -%}
      {%- else -%}
        {%- do conflicts.append(row[0][6:] ~ " (" ~ row[1] ~ ", until " ~ row[2] ~ ")") -%}
      {%- endif -%}
    {%- endfor -%}
  {%- endif -%}
  {%- if (conflicts | length) == 0 -%}
    {%- for key in keys if key not in mine -%}
      {#- The other build let go between the two statements, so neither holds it now. -#}
      {%- do conflicts.append(key[6:] ~ " (held by a build that just ended)") -%}
    {%- endfor -%}
  {%- endif -%}
  {%- if (conflicts | length) > 0 -%}
    {#- on-run-end does not run after an on-run-start error: give back every lease of this run here. -#}
    {%- do dbt_virtual.release_leases_in(leased_schemas + [phys_schema]) -%}
    {{ exceptions.raise_compiler_error(
      "dbt-virtual: another build is creating the same physical table(s) in " ~ phys_schema ~ ": "
      ~ (conflicts | join(', ')) ~ ". None of them was touched. Run again when it finishes: the table is then "
      ~ "reused. If that build was killed, its lease ends at the time shown (vars.dbt_virtual.build_lease_minutes)."
    ) }}
  {%- endif -%}
{%- endmacro %}


{% macro delete_build_leases(phys_schema, env_name) -%}
  {#- Deletes every table lease of `env_name` in `phys_schema`, and the `created:` notes of this invocation
      (`note_created_tables`); no-op without a `_locks` table. -#}
  {%- if adapter.get_relation(database=dbt_virtual.active_database(), schema=phys_schema, identifier='_locks') is not none -%}
    {%- do dbt_virtual.exec_sql_statement(
      "DELETE FROM " ~ dbt_virtual.registry_relation(phys_schema, '_locks')
      ~ " WHERE (owner = " ~ dbt_virtual.sql_string_literal(dbt_virtual.build_lease_owner(env_name))
      ~ " AND environment LIKE 'table:%')"
      ~ " OR owner = " ~ dbt_virtual.sql_string_literal(invocation_id)
    ) -%}
  {%- endif -%}
{%- endmacro %}


{% macro release_leases_in(phys_schemas) -%}
  {#- Without leases, a run without a window may still have written notes (`note_created_tables`). -#}
  {%- if dbt_virtual.build_lease_minutes() > 0 or not dbt_virtual.build_has_window() -%}
    {%- for phys_schema in phys_schemas | unique -%}
      {%- do dbt_virtual.delete_build_leases(phys_schema, dbt_virtual.get_current_env()) -%}
    {%- endfor -%}
  {%- endif -%}
{%- endmacro %}


{% macro release_build_leases(incrementals) -%}
  {#- on-run-end: the registry rows are written, so the leases of this run are no longer needed. The schemas
      come from the selection, not from `results`: dbt leaves the nodes it never started out of those. A run
      with a virtual incremental model sends the DELETE even when it leased nothing: it also clears what a
      killed build of the same environment left. -#}
  {%- set schemas = [] -%}
  {%- for node in incrementals -%}
    {%- do schemas.append(dbt_virtual.physical_schema_for_node(node)) -%}
  {%- endfor -%}
  {%- do dbt_virtual.release_leases_in(schemas) -%}
{%- endmacro %}


{% macro virtual_release_build_leases(env) -%}
  {#- run-operation: the CLI calls it when dbt stopped before on-run-end (exit code 2). By hand: only
      when no build of `env` is running. -#}
  {%- for phys_schema in dbt_virtual.physical_schemas() -%}
    {%- do dbt_virtual.delete_build_leases(phys_schema, env) -%}
  {%- endfor -%}
{%- endmacro %}
