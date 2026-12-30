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


{% macro lease_keys(identifiers) -%}
  {%- set keys = [] -%}
  {%- for identifier in identifiers | unique | sort -%}
    {%- do keys.append('table:' ~ identifier) -%}
  {%- endfor -%}
  {{ return(keys) }}
{%- endmacro %}


{% macro lease_literals(keys) -%}
  {%- set literals = [] -%}
  {%- for key in keys -%}
    {%- do literals.append(dbt_virtual.sql_string_literal(key)) -%}
  {%- endfor -%}
  {{ return(literals | join(', ')) }}
{%- endmacro %}


{% macro live_leases_sql(locks_rel, keys) -%}
  SELECT environment, owner, expires_at
  FROM {{ locks_rel }}
  WHERE environment IN ({{ dbt_virtual.lease_literals(keys) }})
    AND expires_at > {{ dbt_virtual.current_timestamp_sql() }}
  ORDER BY environment
{%- endmacro %}


{% macro try_leases(phys_schema, identifiers, owner, ttl) -%}
  {#- Leases `identifiers` (physical table names in `phys_schema`) for `owner`; returns the ones it did not get,
      each naming its holder. Same two steps as `virtual_acquire_lock`: one conditional write, then read the
      live leases back. The caller releases what it got. -#}
  {%- set locks_rel = dbt_virtual.registry_relation(phys_schema, '_locks') -%}
  {%- set keys = dbt_virtual.lease_keys(identifiers) -%}
  {%- do dbt_virtual.ensure_locks_unique_key(phys_schema, locks_rel) -%}
  {%- if adapter.get_relation(database=dbt_virtual.active_database(), schema=phys_schema, identifier='_locks') is none -%}
    {#- Created earlier in this run, after dbt cached the schema: `delete_build_leases` looks it up. -#}
    {%- do adapter.cache_added(api.Relation.create(database=dbt_virtual.active_database(), schema=phys_schema, identifier='_locks', type='table')) -%}
  {%- endif -%}
  {%- do dbt_virtual.exec_sql_statement(dbt_virtual.lock_upsert_sql(locks_rel, keys, owner, ttl)) -%}
  {%- set live = run_query(dbt_virtual.live_leases_sql(locks_rel, keys)) -%}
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
  {{ return(conflicts) }}
{%- endmacro %}


{% macro lease_conflict_message(phys_schema, conflicts, what='is creating') -%}
  {{ return(
    "dbt-virtual: another build " ~ what ~ " the same physical table(s) in " ~ phys_schema ~ ": "
    ~ (conflicts | join(', ')) ~ ". None of them was touched. Run again when it finishes: the table is then "
    ~ "reused. If that build was killed, its lease ends at the time shown (vars.dbt_virtual.build_lease_minutes)."
  ) }}
{%- endmacro %}


{% macro acquire_build_leases(phys_schema, identifiers, leased_schemas=[], holder=none) -%}
  {#- `try_leases`, or stops the run, naming the other build. on-run-end does not run after an on-run-start
      error, so it first gives back what this run leased, in `leased_schemas` too. -#}
  {%- set owner = holder or dbt_virtual.build_lease_owner(dbt_virtual.get_current_env()) -%}
  {%- set conflicts = dbt_virtual.try_leases(phys_schema, identifiers, owner, dbt_virtual.build_lease_minutes()) -%}
  {%- if (conflicts | length) > 0 -%}
    {%- do dbt_virtual.release_leases_in(leased_schemas + [phys_schema]) -%}
    {{ exceptions.raise_compiler_error(dbt_virtual.lease_conflict_message(
      phys_schema, conflicts, 'or a promotion holds' if holder else 'is creating')) }}
  {%- endif -%}
{%- endmacro %}


{% macro delete_build_leases(phys_schema, env_name, any_run=false) -%}
  {#- Deletes the table leases of `env_name` in `phys_schema` (its build leases and the run leases of this run;
      `any_run`: of every run of `env_name`), and the `created:` notes of this invocation
      (`note_created_tables`). No-op without a `_locks` table. -#}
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


{% macro virtual_release_build_leases(env, any_run=false) -%}
  {#- run-operation: the CLI calls it when dbt stopped before on-run-end (exit code 2), and it then deletes the
      run leases of that run only. By hand, with `any_run: true` for the run leases of a killed run: only when
      no build of `env` is running. -#}
  {%- for phys_schema in dbt_virtual.physical_schemas() -%}
    {%- do dbt_virtual.delete_build_leases(phys_schema, env, any_run=any_run) -%}
  {%- endfor -%}
{%- endmacro %}


{#-
  DECISION(run_leases_for_interval_tables): one writer per `interval` table (spec
  `docs/specs/20261229_interval_tracking.md`, section 2). Every run that writes one holds `table:<physical
  table>` in `_locks` as `run:<environment>:<invocation id>`; `promote` holds it as `promote:<environment>:<lock
  owner>`. A new run of an environment takes over that environment's earlier runs, never a promotion.
-#}

{% macro declares_interval(node) -%}
  {{ return(dbt_virtual.interval_declaration(node) is not none) }}
{%- endmacro %}


{% macro run_lease_owner(env_name) -%}
  {#- The CLI names the run in the environment (a var would make dbt parse the whole project again), so that
      the run-operation after a failed run finds that run's leases and no other's. -#}
  {{ return('run:' ~ env_name ~ ':' ~ (env_var('DBT_VIRTUAL_RUN_ID', '') or invocation_id)) }}
{%- endmacro %}


{% macro promote_lease_owner(env_name, lock_owner) -%}
  {{ return('promote:' ~ env_name ~ ':' ~ lock_owner) }}
{%- endmacro %}


{% macro run_lease_of_env_sql(env_name) -%}
  {#- Not LIKE: `_` in an environment name is a wildcard there. -#}
  {%- set prefix = 'run:' ~ env_name ~ ':' -%}
  {{ return("SUBSTR(owner, 1, " ~ (prefix | length) ~ ") = " ~ dbt_virtual.sql_string_literal(prefix)) }}
{%- endmacro %}


{% macro foreign_leases(phys_schema, identifiers, env_name=none, database=none) -%}
  {#- Read only: the live leases on `identifiers`, except those of the runs and builds of `env_name`. -#}
  {%- set found = [] -%}
  {%- set db = database or dbt_virtual.active_database() -%}
  {%- if adapter.get_relation(database=db, schema=phys_schema, identifier='_locks') is not none -%}
    {%- set locks_rel = dbt_virtual.registry_relation(phys_schema, '_locks', database) -%}
    {%- set live = run_query(dbt_virtual.live_leases_sql(locks_rel, dbt_virtual.lease_keys(identifiers))) -%}
    {%- for row in (live.rows if live else []) -%}
      {%- if env_name is none or not (row[1] == dbt_virtual.build_lease_owner(env_name) or row[1].startswith('run:' ~ env_name ~ ':')) -%}
        {%- do found.append(row[0][6:] ~ " (" ~ row[1] ~ ", until " ~ row[2] ~ ")") -%}
      {%- endif -%}
    {%- endfor -%}
  {%- endif -%}
  {{ return(found) }}
{%- endmacro %}


{% macro this_run() -%}
  {#- What this invocation already did, kept in `graph`: dbt gives every hook of an invocation the same object. The
      project's hooks and this package's can call the same macro. -#}
  {%- set id = invocation_id if invocation_id is defined else '' -%}
  {%- set done = graph.get('_dbt_virtual_this_run') -%}
  {%- if done is none or done['id'] != id -%}
    {%- set done = {'id': id} -%}
    {%- do graph.update({'_dbt_virtual_this_run': done}) -%}
  {%- endif -%}
  {{ return(done) }}
{%- endmacro %}


{% macro keep_leases(phys_schema, identifiers, owner, ttl) -%}
  {#- Returns the leases that `owner` took before and no longer holds. Renews them once half of `ttl` has
      passed, then reads them back. An expired row that still names `owner` was taken by nobody. -#}
  {%- set locks_rel = dbt_virtual.registry_relation(phys_schema, '_locks') -%}
  {%- set keys = dbt_virtual.lease_keys(identifiers) -%}
  {%- set ns = namespace(lost=[], done=false) -%}
  {%- for renewed in [false, true] if keys | length > 0 -%}
    {%- if not ns.done -%}
      {%- if renewed -%}
        {%- do dbt_virtual.exec_sql_statement(dbt_virtual.lock_upsert_sql(locks_rel, keys, owner, ttl)) -%}
      {%- endif -%}
      {%- set rows = run_query(
        "SELECT environment, owner, CASE WHEN expires_at > " ~ dbt_virtual.timestamp_add_minutes_sql(ttl // 2)
        ~ " THEN 2 WHEN expires_at > " ~ dbt_virtual.current_timestamp_sql() ~ " THEN 1 ELSE 0 END FROM "
        ~ locks_rel ~ " WHERE environment IN (" ~ dbt_virtual.lease_literals(keys) ~ ")") -%}
      {%- set mine = {} -%}
      {%- set others = {} -%}
      {%- for row in rows.rows -%}
        {%- if row[1] == owner -%}
          {%- do mine.update({row[0]: row[2] | int}) -%}
        {%- elif (row[2] | int) > 0 -%}
          {%- do others.update({row[0]: row[1]}) -%}
        {%- endif -%}
      {%- endfor -%}
      {%- set ns.done = true -%}
      {%- for key in keys -%}
        {%- if key in others or key not in mine or (renewed and mine[key] == 0) -%}
          {%- do ns.lost.append(key[6:] ~ " (now held by " ~ others.get(key, 'nobody') ~ ")") -%}
        {%- elif mine[key] < 2 -%}
          {%- set ns.done = false -%}
        {%- endif -%}
      {%- endfor -%}
      {%- if ns.lost | length > 0 -%}
        {%- set ns.done = true -%}
      {%- endif -%}
    {%- endif -%}
  {%- endfor -%}
  {{ return(ns.lost) }}
{%- endmacro %}


{% macro acquire_run_leases() -%}
  {#- on-run-start: leases every selected `interval` table, registered or not, `--full-refresh` included. dbt runs
      the root project's hooks before this package's, so `seed_incremental_clones` calls it too. Only the first call
      takes over earlier runs; a later one stops when a newer run took a table in between.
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
  {%- if (tables | length) == 0 -%}
    {{ return('') }}
  {%- endif -%}
  {%- set env_name = dbt_virtual.get_current_env() -%}
  {%- set holder = dbt_virtual.run_lease_owner(env_name) -%}
  {%- if dbt_virtual.this_run().get('leased') -%}
    {%- set lost = [] -%}
    {%- for phys_schema, identifiers in tables.items() -%}
      {%- do lost.extend(dbt_virtual.keep_leases(phys_schema, identifiers, holder, dbt_virtual.build_lease_minutes())) -%}
    {%- endfor -%}
    {%- if (lost | length) > 0 -%}
      {%- do dbt_virtual.release_leases_in(tables.keys() | list) -%}
      {{ exceptions.raise_compiler_error(
        "dbt-virtual: this run lost the lease of " ~ (lost | join(', ')) ~ " before it built anything.") }}
    {%- endif -%}
    {{ return('') }}
  {%- endif -%}
  {#- What refuses the run comes first: an on-run-start error after the lease would leave it behind. -#}
  {%- do dbt_virtual.assert_cli_fingerprints() -%}
  {%- do dbt_virtual.assert_shared_tables_safe() -%}
  {%- if dbt_virtual.interval_var_names() is not none -%}
    {%- do dbt_virtual.interval_window() -%}
    {%- for node in dbt_virtual.selected_virtual_incrementals() if dbt_virtual.records_days(node) -%}
      {%- do dbt_virtual.interval_start(node) -%}
    {%- endfor -%}
  {%- endif -%}
  {#- Every table before the first takeover: a run that cannot start must not stop an earlier one. -#}
  {%- for phys_schema, identifiers in tables.items() -%}
    {%- do dbt_virtual.ensure_registry(locations[phys_schema]) -%}
    {%- set conflicts = dbt_virtual.foreign_leases(phys_schema, identifiers, env_name) -%}
    {%- if (conflicts | length) > 0 -%}
      {{ exceptions.raise_compiler_error(dbt_virtual.lease_conflict_message(phys_schema, conflicts, 'or a promotion holds')) }}
    {%- endif -%}
  {%- endfor -%}
  {%- for phys_schema, identifiers in tables.items() -%}
    {#- A newer run of the same environment takes over at once, so a push never waits for a cancelled run. -#}
    {%- do dbt_virtual.exec_sql_statement(
      "DELETE FROM " ~ dbt_virtual.registry_relation(phys_schema, '_locks')
      ~ " WHERE environment IN (" ~ dbt_virtual.lease_literals(dbt_virtual.lease_keys(identifiers))
      ~ ") AND owner <> " ~ dbt_virtual.sql_string_literal(holder)
      ~ " AND (owner = " ~ dbt_virtual.sql_string_literal(dbt_virtual.build_lease_owner(env_name))
      ~ " OR " ~ dbt_virtual.run_lease_of_env_sql(env_name) ~ ")"
    ) -%}
    {%- do dbt_virtual.acquire_build_leases(phys_schema, identifiers, tables.keys() | list, holder) -%}
  {%- endfor -%}
  {%- do dbt_virtual.this_run().update({'leased': true}) -%}
{%- endmacro %}


{% macro interval_tables_lost_by_this_run(incrementals) -%}
  {#- on-run-end: the physical tables of `interval` models whose lease a newer run took over, whatever this run did
      before that. They are the other run's now: this run neither registers nor drops them. -#}
  {%- set tables = {} -%}
  {%- set lost = [] -%}
  {%- if dbt_virtual.build_lease_minutes() > 0 -%}
    {%- for node in incrementals if dbt_virtual.declares_interval(node) -%}
      {%- set phys_schema = dbt_virtual.physical_schema_for_node(node) -%}
      {%- do tables.setdefault(phys_schema, []).append(dbt_virtual.incremental_table_relation(node, phys_schema).identifier) -%}
    {%- endfor -%}
    {%- set holder = dbt_virtual.run_lease_owner(dbt_virtual.get_current_env()) -%}
    {%- for phys_schema, identifiers in tables.items() -%}
      {%- for entry in dbt_virtual.keep_leases(phys_schema, identifiers, holder, dbt_virtual.build_lease_minutes()) -%}
        {%- do lost.append(entry.split(' (')[0]) -%}
      {%- endfor -%}
    {%- endfor -%}
  {%- endif -%}
  {{ return(lost) }}
{%- endmacro %}


{% macro check_run_lease() -%}
  {#- Model pre-hook of an `interval` model: stops it before it writes when another run or a promotion took
      its table's lease. Renews the lease once half of it has passed. -#}
  {%- if not execute or not dbt_virtual.is_virtual_node(model) or not dbt_virtual.declares_interval(model)
        or (flags.WHICH is defined and flags.WHICH not in ['run', 'build', 'retry']) -%}
    {{ return('') }}
  {%- endif -%}
  {%- do dbt_virtual.check_interval_window(model) -%}
  {%- if dbt_virtual.build_lease_minutes() <= 0 -%}
    {{ return('') }}
  {%- endif -%}
  {%- set lost = dbt_virtual.keep_leases(
    dbt_virtual.physical_schema_for_node(model), [this.identifier],
    dbt_virtual.run_lease_owner(dbt_virtual.get_current_env()), dbt_virtual.build_lease_minutes()) -%}
  {%- if (lost | length) > 0 -%}
    {%- if flags.WHICH is defined and flags.WHICH == 'retry' and var('_dbt_virtual_retry', none) is none -%}
      {{ exceptions.raise_compiler_error(
        "dbt-virtual: `dbt retry` tells no hook what it selects, so it cannot lease the table of `interval` model " ~ model.name
        ~ ". It was not written. Run it with `dbt build --select " ~ model.name ~ "` instead.") }}
    {%- endif -%}
    {{ exceptions.raise_compiler_error(
      "dbt-virtual: this run lost the lease of " ~ (lost | join(', ')) ~ ", so " ~ model.name ~ " was not written.") }}
  {%- endif -%}
{%- endmacro %}
