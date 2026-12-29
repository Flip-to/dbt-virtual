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


{% macro acquire_build_leases(phys_schema, identifiers, leased_schemas=[], holder=none) -%}
  {#- Leases `identifiers` (physical table names in `phys_schema`) or stops the run, naming the other build
      (then it also releases what this run leased in `leased_schemas`).
      Same two steps as `virtual_acquire_lock`: one conditional write, then read the live leases back. -#}
  {%- set ttl = dbt_virtual.build_lease_minutes() -%}
  {%- set owner = holder or dbt_virtual.build_lease_owner(dbt_virtual.get_current_env()) -%}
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
    {#- A refused promotion holds no build lease: the environment's may belong to a running build. -#}
    {%- if not (holder and holder.startswith('promote:')) -%}
      {%- do dbt_virtual.release_leases_in(leased_schemas + [phys_schema]) -%}
    {%- endif -%}
    {%- if holder -%}
      {%- for schema in (leased_schemas + [phys_schema]) | unique -%}
        {%- do dbt_virtual.delete_leases_of(schema, holder) -%}
      {%- endfor -%}
    {%- endif -%}
    {{ exceptions.raise_compiler_error(
      "dbt-virtual: another build " ~ ("or a promotion holds" if holder else "is creating") ~ " the same physical table(s) in " ~ phys_schema ~ ": "
      ~ (conflicts | join(', ')) ~ ". None of them was touched. Run again when it finishes: the table is then "
      ~ "reused. If that build was killed, its lease ends at the time shown (vars.dbt_virtual.build_lease_minutes)."
    ) }}
  {%- endif -%}
{%- endmacro %}


{% macro delete_build_leases(phys_schema, env_name, any_run=false) -%}
  {#- Deletes the table leases of `env_name` in `phys_schema` (its build leases and the run leases of this
      invocation; `any_run`: of every run of `env_name`) and this invocation's `rebuild:` notes
      (`mark_table_rebuilt`). No-op without a `_locks` table. -#}
  {%- if adapter.get_relation(database=dbt_virtual.active_database(), schema=phys_schema, identifier='_locks') is not none -%}
    {%- do dbt_virtual.exec_sql_statement(
      "DELETE FROM " ~ dbt_virtual.registry_relation(phys_schema, '_locks')
      ~ " WHERE (owner = " ~ dbt_virtual.sql_string_literal(dbt_virtual.build_lease_owner(env_name))
      ~ " OR " ~ (dbt_virtual.run_lease_of_env_sql(env_name) if any_run else
                  "owner = " ~ dbt_virtual.sql_string_literal(dbt_virtual.run_lease_owner(env_name)))
      ~ ") AND environment LIKE 'table:%'"
      ~ " OR owner = " ~ dbt_virtual.sql_string_literal(invocation_id)
    ) -%}
  {%- endif -%}
{%- endmacro %}


{% macro release_leases_in(phys_schemas) -%}
  {%- if dbt_virtual.build_lease_minutes() > 0 -%}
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
    {%- do dbt_virtual.delete_build_leases(phys_schema, env, any_run=true) -%}
  {%- endfor -%}
{%- endmacro %}


{#-
  DECISION(run_leases_for_interval_tables): one writer per `interval` table (spec
  `docs/specs/20261229_interval_tracking.md`, section 2). Every run that writes one holds `table:<physical
  table>` in `_locks` as `run:<environment>:<invocation id>`; `promote` holds it as `promote:<environment>:<lock
  owner>`. A new run of an environment takes over that environment's earlier runs, never a promotion.
-#}

{% macro declares_interval(node) -%}
  {%- set config = dbt_virtual.node_attr(node, 'config', {}) -%}
  {%- set meta = dbt_virtual.node_attr(config, 'meta', {}) or dbt_virtual.node_attr(node, 'meta', {}) or {} -%}
  {%- set declared = (meta.get('dbt_virtual') or {}).get('interval') -%}
  {{ return(declared is not none) }}
{%- endmacro %}


{% macro run_lease_owner(env_name) -%}
  {{ return('run:' ~ env_name ~ ':' ~ invocation_id) }}
{%- endmacro %}


{% macro promote_lease_owner(env_name, lock_owner) -%}
  {{ return('promote:' ~ env_name ~ ':' ~ lock_owner) }}
{%- endmacro %}


{% macro run_lease_of_env_sql(env_name) -%}
  {#- Not LIKE: `_` in an environment name is a wildcard there. -#}
  {%- set prefix = 'run:' ~ env_name ~ ':' -%}
  {{ return("SUBSTR(owner, 1, " ~ (prefix | length) ~ ") = " ~ dbt_virtual.sql_string_literal(prefix)) }}
{%- endmacro %}


{% macro delete_leases_of(phys_schema, holder) -%}
  {%- if adapter.get_relation(database=dbt_virtual.active_database(), schema=phys_schema, identifier='_locks') is not none -%}
    {%- do dbt_virtual.exec_ddl_dml(
      "DELETE FROM " ~ dbt_virtual.registry_relation(phys_schema, '_locks')
      ~ " WHERE owner = " ~ dbt_virtual.sql_string_literal(holder) ~ " AND environment LIKE 'table:%'"
    ) -%}
  {%- endif -%}
{%- endmacro %}


{% macro acquire_run_leases() -%}
  {#- on-run-start: leases every selected `interval` table, registered or not, `--full-refresh` included.
      A model without the `check_run_lease()` pre-hook is refused: nothing else stops a run that lost its lease. -#}
  {%- if not execute or dbt_virtual.build_lease_minutes() <= 0
        or (flags.WHICH is defined and flags.WHICH not in ['run', 'build', 'retry']) -%}
    {{ return('') }}
  {%- endif -%}
  {%- set tables = {} -%}
  {%- set locations = {} -%}
  {%- set unchecked = [] -%}
  {%- for node in dbt_virtual.selected_virtual_incrementals() -%}
    {%- if dbt_virtual.declares_interval(node) -%}
      {%- set node_cfg = dbt_virtual.node_attr(node, 'config', {}) -%}
      {%- if 'check_run_lease' not in (dbt_virtual.node_attr(node_cfg, 'pre-hook', []) | string) -%}
        {%- do unchecked.append(dbt_virtual.node_attr(node, 'name', '')) -%}
      {%- endif -%}
      {%- set phys_schema = dbt_virtual.physical_schema_for_node(node) -%}
      {%- if phys_schema not in tables -%}
        {%- do tables.update({phys_schema: []}) -%}
        {%- do locations.update({phys_schema: dbt_virtual.node_location(node)}) -%}
      {%- endif -%}
      {%- do tables[phys_schema].append(dbt_virtual.node_attr(node, 'alias', dbt_virtual.node_attr(node, 'name', ''))) -%}
    {%- endif -%}
  {%- endfor -%}
  {%- if (unchecked | length) > 0 -%}
    {{ exceptions.raise_compiler_error(
      "dbt-virtual: `interval` model(s) " ~ (unchecked | sort | join(', ')) ~ " have no lease check. Add "
      ~ "`+pre-hook: \"{{ '{{' }} dbt_virtual.check_run_lease() {{ '}}' }}\"` to them.") }}
  {%- endif -%}
  {%- set env_name = dbt_virtual.get_current_env() -%}
  {%- set holder = dbt_virtual.run_lease_owner(env_name) -%}
  {%- set leased = [] -%}
  {%- for phys_schema, identifiers in tables.items() -%}
    {%- do dbt_virtual.ensure_registry(locations[phys_schema]) -%}
    {%- set keys = [] -%}
    {%- for identifier in identifiers -%}
      {%- do keys.append(dbt_virtual.sql_string_literal('table:' ~ identifier)) -%}
    {%- endfor -%}
    {#- A newer run of the same environment takes over at once, so a push never waits for a cancelled run. -#}
    {%- do dbt_virtual.exec_sql_statement(
      "DELETE FROM " ~ dbt_virtual.registry_relation(phys_schema, '_locks')
      ~ " WHERE environment IN (" ~ (keys | join(', ')) ~ ") AND owner <> " ~ dbt_virtual.sql_string_literal(holder)
      ~ " AND (owner = " ~ dbt_virtual.sql_string_literal(dbt_virtual.build_lease_owner(env_name))
      ~ " OR " ~ dbt_virtual.run_lease_of_env_sql(env_name) ~ ")"
    ) -%}
    {%- do dbt_virtual.acquire_build_leases(phys_schema, identifiers, leased, holder) -%}
    {%- do leased.append(phys_schema) -%}
  {%- endfor -%}
{%- endmacro %}


{% macro check_run_lease() -%}
  {#- Model pre-hook of an `interval` model: stops it before it writes when another run or a promotion took
      its table's lease. Renews the lease once half of it has passed. -#}
  {%- if not execute or dbt_virtual.build_lease_minutes() <= 0 or not dbt_virtual.is_virtual_node(model)
        or not dbt_virtual.declares_interval(model)
        or (flags.WHICH is defined and flags.WHICH not in ['run', 'build', 'retry']) -%}
    {{ return('') }}
  {%- endif -%}
  {%- set phys_schema = dbt_virtual.physical_schema_for_node(model) -%}
  {%- set locks_rel = dbt_virtual.registry_relation(phys_schema, '_locks') -%}
  {%- set holder = dbt_virtual.run_lease_owner(dbt_virtual.get_current_env()) -%}
  {%- set key = 'table:' ~ this.identifier -%}
  {%- set ttl = dbt_virtual.build_lease_minutes() -%}
  {%- set rows = run_query(
    "SELECT owner, CASE WHEN expires_at > " ~ dbt_virtual.timestamp_add_minutes_sql(ttl // 2) ~ " THEN 1 ELSE 0 END FROM "
    ~ locks_rel ~ " WHERE environment = " ~ dbt_virtual.sql_string_literal(key)) -%}
  {%- set ns = namespace(mine=false, fresh=false, other='nobody') -%}
  {%- for row in rows.rows -%}
    {%- if row[0] == holder -%}
      {%- set ns.mine = true -%}
      {%- set ns.fresh = (row[1] | int) == 1 -%}
    {%- else -%}
      {%- set ns.other = row[0] -%}
    {%- endif -%}
  {%- endfor -%}
  {%- if not ns.mine -%}
    {{ exceptions.raise_compiler_error(
      "dbt-virtual: this run lost the lease of " ~ this ~ " (now held by " ~ ns.other ~ "), so " ~ model.name
      ~ " was not written.") }}
  {%- endif -%}
  {%- if not ns.fresh -%}
    {%- do dbt_virtual.exec_sql_statement(dbt_virtual.lock_upsert_sql(locks_rel, [key], holder, ttl)) -%}
  {%- endif -%}
{%- endmacro %}
