{#-
  Promotion guards: an incomplete table must never reach a target environment.

  - `object_build_quality`   'partial' for an object that a windowed / `--empty` build made, else 'full'.
  - `seal_release_sql`       marks a release sealed once `dbt build` finished for all of it.
  - `promotion_guard_problems` fingerprint / partial / sealed checks used by `virtual_promote`.
  - `partition_coverage_sql` BigQuery partition comparison used by `virtual_audit`.
-#}

{% macro build_partial_reasons(ignore=[]) -%}
  {#- Why this dbt invocation builds only part of the data. Empty list = a full build. `ignore`: var names that do
      not count. -#}
  {%- set cfg = dbt_virtual.get_config() -%}
  {%- set reasons = [] -%}
  {%- if flags is defined and flags.EMPTY -%}
    {%- do reasons.append('dbt --empty') -%}
  {%- endif -%}
  {%- for var_name in (cfg.get('partial_build_vars') or []) if var_name not in ignore -%}
    {%- set var_value = var(var_name, none) -%}
    {%- if var_value is not none and var_value != '' -%}
      {%- do reasons.append("var '" ~ var_name ~ "' is set") -%}
    {%- endif -%}
  {%- endfor -%}
  {%- if var('_dbt_virtual_partial', false) in [true, 'true', 'True', 'TRUE', 1] -%}
    {%- do reasons.append('_dbt_virtual_partial') -%}
  {%- endif -%}
  {{ return(reasons) }}
{%- endmacro %}


{% macro looks_like_date(value) -%}
  {#- `YYYY-MM-DD` with or without a time, or `YYYYMMDD`. -#}
  {%- set s = (value | string | trim) -%}
  {%- if s | length >= 10 and s[4] == '-' and s[7] == '-' and s[:4].isdigit() and s[5:7].isdigit()
        and s[8:10].isdigit() and (s | length == 10 or s[10] in [' ', 'T']) -%}
    {{ return(true) }}
  {%- endif -%}
  {{ return(s | length == 8 and s.isdigit() and s[:2] in ['19', '20']
      and 1 <= (s[4:6] | int) <= 12 and 1 <= (s[6:8] | int) <= 31) }}
{%- endmacro %}


{% macro has_cli_window() -%}
  {#- `dbt-virtual build` / `run` got `--start` or `--end`. -#}
  {{ return(true if var('_dbt_virtual_start', none) or var('_dbt_virtual_end', none) else false) }}
{%- endmacro %}


{% macro date_window_vars() -%}
  {#-
    Names of the `--vars` whose value holds a date: the package cannot know which vars are windows, so any date
    counts unless the var is listed in `complete_build_vars`. The `_dbt_virtual_*` vars are the package's own
    (a release id can look like a date), except the CLI's `--start` / `--end`, which count whatever their value.
    dbt's `--event-time-start` / `--event-time-end` and `--sample` count too.
    DECISION(dates_in_vars_make_new_objects_partial).
  -#}
  {%- set found = [] -%}
  {%- set args = invocation_args_dict if invocation_args_dict is defined else {} -%}
  {#- Not in the Jinja `flags` (dbt-core 1.12). -#}
  {%- if args.get('event_time_start') or args.get('event_time_end') -%}
    {%- do found.append('--event-time-start / --event-time-end') -%}
  {%- endif -%}
  {%- if args.get('sample') -%}
    {%- do found.append('--sample') -%}
  {%- endif -%}
  {%- if dbt_virtual.has_cli_window() -%}
    {%- do found.append('--start / --end') -%}
  {%- endif -%}
  {%- set given = args.get('vars') -%}
  {%- if given is string -%}
    {%- set given = fromyaml(given) -%}
  {%- endif -%}
  {%- if given is not mapping -%}
    {{ return(found) }}
  {%- endif -%}
  {%- set complete = dbt_virtual.get_config().get('complete_build_vars') or [] -%}
  {%- for name, value in given.items() -%}
    {%- if not (name | string).startswith('_dbt_virtual_') and name != 'dbt_virtual' and name not in complete -%}
      {#- A work list: the value may be a list or a mapping. -#}
      {%- set todo = [value] -%}
      {%- for _ in range(1000) if todo -%}
        {%- set item = todo.pop() -%}
        {%- if item is mapping -%}
          {%- do todo.extend(item.values() | list) -%}
        {%- elif item is not string and item is iterable -%}
          {%- do todo.extend(item | list) -%}
        {%- elif item is not none and dbt_virtual.looks_like_date(item) and name not in found -%}
          {%- do found.append(name) -%}
        {%- endif -%}
      {%- endfor -%}
    {%- endif -%}
  {%- endfor -%}
  {{ return(found) }}
{%- endmacro %}


{% macro build_has_window() -%}
  {#- True when this run may load only part of the data: a partial reason or a date window. -#}
  {{ return((dbt_virtual.build_partial_reasons() | length) > 0 or (dbt_virtual.date_window_vars() | length) > 0) }}
{%- endmacro %}


{% macro mark_tables_partial_sql(phys_schema, tables) -%}
  {#- The statements that make every registration of `tables` partial: one row alone would lose the mark when its
      pointer moves to another table or its environment is dropped. -#}
  {%- set identifiers = [] -%}
  {%- for table in tables -%}
    {%- do identifiers.append(dbt_virtual.sql_string_literal(phys_schema ~ '.' ~ table)) -%}
  {%- endfor -%}
  {%- set statements = [] -%}
  {%- for registry_table in (['_environments', '_releases'] if identifiers else []) -%}
    {%- do statements.append(
      "UPDATE " ~ dbt_virtual.registry_relation(phys_schema, registry_table) ~ " SET build_quality = 'partial'"
      ~ " WHERE resource_type = 'model' AND physical_identifier IN (" ~ (identifiers | join(', ')) ~ ")"
    ) -%}
  {%- endfor -%}
  {{ return(statements) }}
{%- endmacro %}


{% macro mark_tables_partial(phys_schema, tables) -%}
  {#- Also called before a run over a window creates again a registered table that is gone: written first, it holds when
      the model fails, when only some microbatch batches succeed, and in a `dbt retry`. -#}
  {%- for statement_sql in dbt_virtual.mark_tables_partial_sql(phys_schema, tables) -%}
    {%- do dbt_virtual.exec_sql_statement(statement_sql) -%}
  {%- endfor -%}
{%- endmacro %}


{% macro mark_gone_tables_partial(nodes) -%}
  {#- `mark_tables_partial` for a `--full-refresh`, which seeds nothing: every registered table of `nodes` that is gone. -#}
  {%- set registered = {} -%}
  {%- for node in nodes -%}
    {%- set phys_schema = dbt_virtual.physical_schema_for_node(node) -%}
    {%- if phys_schema not in registered -%}
      {%- do dbt_virtual.ensure_registry(dbt_virtual.node_location(node)) -%}
      {%- do registered.update({phys_schema: dbt_virtual.physical_table_quality(phys_schema)}) -%}
    {%- endif -%}
    {%- set table_rel = dbt_virtual.incremental_table_relation(node, phys_schema) -%}
    {%- if registered[phys_schema].get(table_rel.identifier, 'partial') != 'partial'
          and dbt_virtual.find_physical_table(table_rel, true) is none -%}
      {%- do dbt_virtual.mark_tables_partial(phys_schema, [table_rel.identifier]) -%}
    {%- endif -%}
  {%- endfor -%}
{%- endmacro %}


{% macro note_created_tables(phys_schema, tables) -%}
  {#- Notes in `_locks` the `partial` tables that were gone and that this run, without a window, builds again: only
      this run may register them as `full`. `registry_before_write` reads the notes. -#}
  {%- set locks_rel = dbt_virtual.registry_relation(phys_schema, '_locks') -%}
  {%- set keys = [] -%}
  {%- set literals = [] -%}
  {%- for table in tables -%}
    {%- do keys.append('created:' ~ table) -%}
    {%- do literals.append(dbt_virtual.sql_string_literal('created:' ~ table)) -%}
  {%- endfor -%}
  {%- do dbt_virtual.ensure_locks_unique_key(phys_schema, locks_rel) -%}
  {%- if adapter.get_relation(database=dbt_virtual.active_database(), schema=phys_schema, identifier='_locks') is none -%}
    {%- do adapter.cache_added(api.Relation.create(database=dbt_virtual.active_database(), schema=phys_schema, identifier='_locks', type='table')) -%}
  {%- endif -%}
  {%- do dbt_virtual.exec_sql_statement("DELETE FROM " ~ locks_rel ~ " WHERE environment IN (" ~ (literals | join(', ')) ~ ")") -%}
  {%- do dbt_virtual.exec_sql_statement(dbt_virtual.lock_upsert_sql(locks_rel, keys, invocation_id, 1440)) -%}
{%- endmacro %}


{% macro tables_created_by_this_run(phys_schema) -%}
  {%- set found = [] -%}
  {%- if adapter.get_relation(database=dbt_virtual.active_database(), schema=phys_schema, identifier='_locks') is not none -%}
    {%- set rows = run_query(
      "SELECT environment FROM " ~ dbt_virtual.registry_relation(phys_schema, '_locks')
      ~ " WHERE environment LIKE 'created:%' AND owner = " ~ dbt_virtual.sql_string_literal(invocation_id)
    ) -%}
    {%- for row in (rows.rows if rows else []) -%}
      {%- do found.append(row[0].split(':', 1)[1]) -%}
    {%- endfor -%}
  {%- endif -%}
  {{ return(found) }}
{%- endmacro %}


{% macro drop_unfinished_tables(incrementals, results) -%}
  {#- on-run-end, while the leases are held: a table of `note_created_tables` whose model did not finish is dropped,
      so the next run finds it gone again and builds it; it would stop at a `partial` table that exists. Without
      leases another build may be using the table: it stays, `partial`. So does the table of a partly successful
      microbatch model, for `dbt retry`. -#}
  {%- if dbt_virtual.build_lease_minutes() == 0 -%}
    {{ return('') }}
  {%- endif -%}
  {%- set finished = [] -%}
  {%- for r in results if (r.status | string | lower).split('.')[-1] in ['success', 'pass', 'partial success', 'partialsuccess'] -%}
    {%- do finished.append(dbt_virtual.node_attr(r.node, 'unique_id', '')) -%}
  {%- endfor -%}
  {%- set unfinished = {} -%}
  {%- for node in incrementals if dbt_virtual.node_attr(node, 'unique_id', '') not in finished -%}
    {%- do unfinished.setdefault(dbt_virtual.physical_schema_for_node(node), []).append(node) -%}
  {%- endfor -%}
  {%- for phys_schema, nodes in unfinished.items() -%}
    {%- set created = dbt_virtual.tables_created_by_this_run(phys_schema) -%}
    {%- set dropped = [] -%}
    {%- for node in nodes -%}
      {%- set table_rel = dbt_virtual.incremental_table_relation(node, phys_schema) -%}
      {%- if table_rel.identifier in created -%}
        {{ log("dbt-virtual: dropping " ~ table_rel ~ ": this run created it and its model did not finish.", info=True) }}
        {%- do dbt_virtual.exec_sql_statement(dbt_virtual.drop_object_if_exists_sql(table_rel, 'table')) -%}
        {%- if dbt_virtual.records_days(node) -%}
          {%- do dropped.append(table_rel.identifier) -%}
        {%- endif -%}
      {%- endif -%}
    {%- endfor -%}
    {%- do dbt_virtual.forget_days(phys_schema, dropped) -%}
  {%- endfor -%}
{%- endmacro %}


{% macro appends_to_table(node) -%}
  {#- An incremental model that is not full-refreshed keeps what its table already holds, and misses. -#}
  {%- set node_cfg = dbt_virtual.node_attr(node, 'config', {}) -%}
  {%- set full_refresh = dbt_virtual.node_attr(node_cfg, 'full_refresh', none) -%}
  {%- if full_refresh is none -%}
    {%- set full_refresh = flags.FULL_REFRESH -%}
  {%- endif -%}
  {{ return(dbt_virtual.node_attr(node_cfg, 'materialized', '') == 'incremental' and not full_refresh) }}
{%- endmacro %}


{% macro registry_before_write(phys_schema, nodes) -%}
  {#-
    What the registry says about `nodes` before this run writes, for `object_build_quality`. Each read is a job on
    BigQuery, so each is made only when its answer is used: `pointers` (environment rows) with a date window
    (with `--start` / `--end`, only for a node that appends: views and routines are `partial` anyway),
    and `tables` ({physical table: latest quality}) when a node appends to its table. A table of
    `note_created_tables` is left out of `tables`: its rows describe the one that was gone.
  -#}
  {%- set found = {'pointers': [], 'tables': {}} -%}
  {%- if (dbt_virtual.build_partial_reasons() | length) > 0 -%}
    {{ return(found) }}
  {%- endif -%}
  {%- set names = [] -%}
  {%- set appended = [] -%}
  {%- for node in nodes -%}
    {%- set name = dbt_virtual.node_attr(node, 'name', '') -%}
    {%- if dbt_virtual.appends_to_table(node) -%}
      {%- do appended.append(dbt_virtual.node_attr(node, 'alias', name) or name) -%}
    {%- endif -%}
    {%- if dbt_virtual.appends_to_table(node) or (not dbt_virtual.has_cli_window()
          and dbt_virtual.node_attr(dbt_virtual.node_attr(node, 'config', {}), 'materialized', '') != 'table') -%}
      {%- do names.append(dbt_virtual.sql_string_literal(name)) -%}
    {%- endif -%}
  {%- endfor -%}
  {%- if (names | length) > 0 and (dbt_virtual.date_window_vars() | length) > 0 -%}
    {%- set rows = run_query(
      "SELECT model_name, resource_type, fingerprint, physical_identifier, build_quality FROM "
      ~ dbt_virtual.registry_relation(phys_schema, '_environments')
      ~ " WHERE model_name IN (" ~ (names | unique | join(', ')) ~ ")"
    ) -%}
    {%- do found['pointers'].extend(rows.rows if rows else []) -%}
  {%- endif -%}
  {%- if (appended | length) > 0 -%}
    {%- do found['tables'].update(dbt_virtual.physical_table_quality(phys_schema)) -%}
    {%- set partial = [] -%}
    {%- for table in appended if found['tables'].get(table) == 'partial' -%}
      {%- do partial.append(table) -%}
    {%- endfor -%}
    {%- if (partial | length) > 0 and not dbt_virtual.build_has_window() -%}
      {%- for table in dbt_virtual.tables_created_by_this_run(phys_schema) -%}
        {%- do found['tables'].pop(table, none) -%}
      {%- endfor -%}
    {%- endif -%}
  {%- endif -%}
  {{ return(found) }}
{%- endmacro %}


{% macro object_build_quality(registry, node, resource_type, fingerprint, physical_identifier) -%}
  {#-
    `build_quality` of one object this run wrote.
    TECH_DEBT(partial_run_can_overwrite_a_full_table): written only after the table is.
    An append to a `partial` table leaves it `partial`: only a rebuild of the whole table (`--full-refresh`, a
    `table` model) makes it `full`.
    With dates in `--vars`, or `--start` / `--end`, an object the run creates is `partial`. It stays `full` when the run only added to a
    complete one: an incremental table that an environment already points at as complete, or a view / routine whose
    fingerprint an environment already holds as complete. Only pointers prove that an object existed: `gc` keeps
    every table a pointer names, not every table a release row names. With `--start` / `--end`, every view and
    routine the run deploys is `partial`.
  -#}
  {%- if (dbt_virtual.build_partial_reasons() | length) > 0 -%}
    {{ return('partial') }}
  {%- endif -%}
  {%- set appends = resource_type == 'model' and dbt_virtual.appends_to_table(node) -%}
  {%- if appends and registry['tables'].get(physical_identifier.split('.')[-1]) == 'partial' -%}
    {{ return('partial') }}
  {%- endif -%}
  {%- if (dbt_virtual.date_window_vars() | length) == 0 -%}
    {{ return('full') }}
  {%- endif -%}
  {%- if resource_type == 'model' and not appends -%}
    {{ return('partial') }}
  {%- endif -%}
  {#- The fingerprint is computed without `--start` / `--end`, so a complete view with the same one proves nothing. -#}
  {%- if resource_type != 'model' and dbt_virtual.has_cli_window() -%}
    {{ return('partial') }}
  {%- endif -%}
  {%- set name = dbt_virtual.node_attr(node, 'name', '') -%}
  {%- set seen = namespace(full=false, partial=false) -%}
  {%- for row in registry['pointers'] -%}
    {%- if (row[3] == physical_identifier if resource_type == 'model'
          else (row[0] == name and row[1] == resource_type and row[2] == fingerprint)) -%}
      {%- if row[4] == 'partial' -%}
        {%- set seen.partial = true -%}
      {%- else -%}
        {%- set seen.full = true -%}
      {%- endif -%}
    {%- endif -%}
  {%- endfor -%}
  {#- The pointers of one table can disagree; `tables` has the latest word, checked above. -#}
  {{ return('full' if seen.full and (appends or not seen.partial) else 'partial') }}
{%- endmacro %}


{% macro seal_release_sql(physical_schema, release_id) -%}
  UPDATE {{ dbt_virtual.registry_relation(physical_schema, '_releases') }}
  SET sealed_at = {{ dbt_virtual.current_timestamp_sql() }}
  WHERE release_id = '{{ release_id }}' AND sealed_at IS NULL
{%- endmacro %}


{% macro version_conditions(versions) -%}
  {#- `(model_name = ... AND fingerprint = ...)` for each `[name, fingerprint]`. -#}
  {%- set out = [] -%}
  {%- for version in versions -%}
    {%- do out.append("(model_name = " ~ dbt_virtual.sql_string_literal(version[0]) ~ " AND fingerprint = " ~ dbt_virtual.sql_string_literal(version[1]) ~ ")") -%}
  {%- endfor -%}
  {{ return(out) }}
{%- endmacro %}


{% macro current_version_conditions(names) -%}
  {#- `version_conditions` for the current version of each of `names`. -#}
  {%- set fps = dbt_virtual.get_precomputed_fps() -%}
  {%- set versions = [] -%}
  {%- for name in names | unique if fps.get(name) -%}
    {%- do versions.append([name, fps[name]]) -%}
  {%- endfor -%}
  {{ return(dbt_virtual.version_conditions(versions)) }}
{%- endmacro %}


{% macro unseal_release(release_id, env) -%}
  {#- After a failed build: the seal of an earlier build does not cover what this one changed. -#}
  {%- for location in dbt_virtual.physical_locations() -%}
    {%- do dbt_virtual.ensure_registry(location) -%}
    {%- do dbt_virtual.exec_sql_statement(
      "UPDATE " ~ dbt_virtual.registry_relation(dbt_virtual.physical_schema_for(location), '_releases')
      ~ " SET sealed_at = NULL WHERE release_id = " ~ dbt_virtual.sql_string_literal(release_id)
      ~ " AND source_environment = " ~ dbt_virtual.sql_string_literal(env) ~ " AND sealed_at IS NOT NULL"
    ) -%}
  {%- endfor -%}
{%- endmacro %}


{% macro mark_failed(names, release_id, env) -%}
  {#- Gives the current version of each of `names` the status `failed`: `virtual_snapshot_release` seals no release with
      it until a build runs it successfully. -#}
  {%- set conditions = dbt_virtual.current_version_conditions(names) -%}
  {%- for location in dbt_virtual.physical_locations() if (conditions | length) > 0 -%}
    {%- do dbt_virtual.ensure_registry(location) -%}
    {%- for versions in conditions | batch(200) -%}
      {%- do dbt_virtual.exec_sql_statement(
        "UPDATE " ~ dbt_virtual.registry_relation(dbt_virtual.physical_schema_for(location), '_releases')
        ~ " SET status = 'failed' WHERE release_id = " ~ dbt_virtual.sql_string_literal(release_id)
        ~ " AND source_environment = " ~ dbt_virtual.sql_string_literal(env)
        ~ " AND status = 'candidate' AND (" ~ (versions | join(' OR ')) ~ ")"
      ) -%}
    {%- endfor -%}
  {%- endfor -%}
{%- endmacro %}


{% macro clear_failed(names, env) -%}
  {#- Takes the mark of `mark_failed` from the current versions of `names`, in every release of `env`. -#}
  {%- set conditions = dbt_virtual.current_version_conditions(names) -%}
  {%- for location in dbt_virtual.physical_locations() if (conditions | length) > 0 -%}
    {%- do dbt_virtual.ensure_registry(location) -%}
    {%- for versions in conditions | batch(200) -%}
      {%- do dbt_virtual.exec_sql_statement(
        "UPDATE " ~ dbt_virtual.registry_relation(dbt_virtual.physical_schema_for(location), '_releases')
        ~ " SET status = CASE WHEN release_id LIKE '%:superseded' THEN 'expired' ELSE 'candidate' END WHERE source_environment = "
        ~ dbt_virtual.sql_string_literal(env) ~ " AND status = 'failed' AND (" ~ (versions | join(' OR ')) ~ ")"
      ) -%}
    {%- endfor -%}
  {%- endfor -%}
{%- endmacro %}


{% macro stop_unsealed(blocked, env, release_id) -%}
  {#- Fails the build of a release that `virtual_snapshot_release` did not seal. -#}
  {%- if blocked -%}
    {{ exceptions.raise_compiler_error(
      "dbt-virtual: release " ~ release_id ~ " is not sealed. The last build of " ~ (blocked | join(', ')) ~ " failed, and no `build --release` has run it successfully since. Run `dbt-virtual build --env "
      ~ env ~ " --release " ~ release_id ~ " --select " ~ (blocked | join(' ')) ~ "` with the `--target`, `--vars`, `--start` and `--end` of this build, and without `--state-file`.") }}
  {%- endif -%}
{%- endmacro %}


{% macro read_release(release_id) -%}
  {#- The rows of a release in every location: `rows` (`[name, fingerprint, status, environment]`), `promoted` (some
      location has it promoted or rolled back) and `versions` (`{name: [fingerprints]}` that a rollback deploys). A
      promotion marks every row, one location after the other: a location it has not reached counts with all its rows. -#}
  {%- set out = {'rows': [], 'promoted': false, 'versions': {}} -%}
  {%- for location in dbt_virtual.physical_locations() -%}
    {%- do dbt_virtual.ensure_registry(location) -%}
    {%- set result = run_query(
      "SELECT DISTINCT model_name, fingerprint, status, source_environment FROM "
      ~ dbt_virtual.registry_relation(dbt_virtual.physical_schema_for(location), '_releases')
      ~ " WHERE release_id = " ~ dbt_virtual.sql_string_literal(release_id)
    ) -%}
    {%- set rows = (result.rows if result else []) | map('list') | list -%}
    {%- set done = rows | selectattr(2, 'in', ['promoted', 'rolled_back']) | list -%}
    {%- do out['rows'].extend(rows) -%}
    {%- if done -%}
      {%- do out.update({'promoted': true}) -%}
    {%- endif -%}
    {%- for row in done or rows -%}
      {%- do out['versions'].setdefault(row[0], []).append(row[1]) -%}
    {%- endfor -%}
  {%- endfor -%}
  {{ return(out) }}
{%- endmacro %}


{% macro stop_if_promoted(release_id=var('_dbt_virtual_release', ''), snapshot=var('_dbt_virtual_snapshot', false)) -%}
  {#- DECISION(promotion_guards): a promoted release is what a rollback to it restores, so no build gives it another
      version of an object, or a new object. Stops `dbt-virtual build --release` (`snapshot`) before it leases, clones or
      builds anything. The CLI puts what its `--select` / `--exclude` match in `_dbt_virtual_selected`; without a selector
      every object counts. Keeps what it read for the check at the end (`added_to_promoted_release`). -#}
  {%- if release_id == '' or 'release_before' in dbt_virtual.this_run() -%}
    {{ return('') }}
  {%- endif -%}
  {%- set release = dbt_virtual.read_release(release_id) -%}
  {%- do dbt_virtual.this_run().update({'release_before': release}) -%}
  {%- if not snapshot or not release['promoted'] -%}
    {{ return('') }}
  {%- endif -%}
  {%- set fps = dbt_virtual.get_precomputed_fps() -%}
  {%- set selected = var('_dbt_virtual_selected', none) -%}
  {%- set models = dbt_virtual.snapshot_models_map() -%}
  {%- set missing = [] -%}
  {%- for name in (selected if selected is not none else fps | list) if fps.get(name) and fps[name] not in release['versions'].get(name, [])
        and models.get(name, {}).get('materialized', 'table') in dbt_virtual.release_materializations() -%}
    {%- do missing.append(name) -%}
  {%- endfor -%}
  {%- if missing -%}
    {{ exceptions.raise_compiler_error(
      "dbt-virtual: release " ~ release_id ~ " was already promoted, without the current version of " ~ (missing | sort | join(', '))
      ~ ". A rollback to it restores what it holds. Nothing was built. Build the changed code under a new `--release`.") }}
  {%- endif -%}
{%- endmacro %}


{% macro added_to_promoted_release(release_id, env, written) -%}
  {#- At the end of a run: a release can be promoted since the build started, and `dbt build` by hand is not stopped at
      the start. `written`: the `[name, fingerprint]` this run is about to register; post-hooks have registered theirs.
      Returns whether the release is `promoted`, the versions it `held` before this run, and those the run `added`. -#}
  {%- set out = {'promoted': false, 'held': [], 'added': []} -%}
  {%- set release = dbt_virtual.read_release(release_id) if release_id != '' else out -%}
  {%- if not release['promoted'] -%}
    {{ return(out) }}
  {%- endif -%}
  {%- do out.update({'promoted': true}) -%}
  {%- for row in dbt_virtual.this_run().get('release_before', {}).get('rows', []) -%}
    {%- do out['held'].append(row[:2]) -%}
  {%- endfor -%}
  {%- set open = written | list -%}
  {%- for row in release['rows'] -%}
    {%- if row[2] in ['promoted', 'rolled_back'] -%}
      {%- do out['held'].append(row[:2]) -%}
    {%- elif row[2] in ['candidate', 'failed'] and row[3] == env -%}
      {%- do open.append(row[:2]) -%}
    {%- endif -%}
  {%- endfor -%}
  {%- for version in open if version not in out['held'] and version not in out['added'] -%}
    {%- do out['added'].append(version) -%}
  {%- endfor -%}
  {{ return(out) }}
{%- endmacro %}


{% macro leave_promoted_release(release_id, env, versions) -%}
  {#- Takes the `versions` that a run added out of a promoted release. -#}
  {%- for some in dbt_virtual.version_conditions(versions) | batch(200) -%}
    {%- for location in dbt_virtual.physical_locations() -%}
      {%- do dbt_virtual.exec_sql_statement(dbt_virtual.supersede_rows_sql(
        dbt_virtual.physical_schema_for(location), release_id, env, "status IN ('candidate', 'failed') AND (" ~ (some | join(' OR ')) ~ ")"
      )) -%}
    {%- endfor -%}
  {%- endfor -%}
{%- endmacro %}


{% macro supersede_rows_sql(physical_schema, release_id, env, condition) -%}
  {#- Takes rows of `env` out of a release but keeps them in the table: `virtual_gc` finds an old table by its row on
      DuckDB and PostgreSQL, and the row of a view or routine can hold the only copy of the DDL of a version that some
      environment still points at. Nothing promotes or rolls back to `<release_id>:superseded`. -#}
  UPDATE {{ dbt_virtual.registry_relation(physical_schema, '_releases') }}
  SET status = CASE WHEN status = 'failed' THEN 'failed' ELSE 'expired' END, release_id = {{ dbt_virtual.sql_string_literal(release_id ~ ':superseded') }}
  WHERE release_id = {{ dbt_virtual.sql_string_literal(release_id) }} AND source_environment = {{ dbt_virtual.sql_string_literal(env) }} AND {{ condition }}
{%- endmacro %}


{% macro virtual_seal_release(release_id='') -%}
  {#- Manually seals a release, e.g. one created before sealing existed after you verified its tables:
      `dbt run-operation virtual_seal_release --args '{release_id: v1}'`. -#}
  {%- if release_id == '' -%}
    {{ exceptions.raise_compiler_error("dbt-virtual seal-release: release_id is required.") }}
  {%- endif -%}
  {#- A release spans the registries of every location (one per BigQuery region). -#}
  {%- for location in dbt_virtual.physical_locations() -%}
    {%- do dbt_virtual.ensure_registry(location) -%}
    {%- do dbt_virtual.exec_ddl_dml(dbt_virtual.seal_release_sql(dbt_virtual.physical_schema_for(location), release_id)) -%}
  {%- endfor -%}
  {{ log("dbt-virtual seal-release: sealed release " ~ release_id ~ ".", info=True) }}
{%- endmacro %}


{% macro latest_quality(table_quality, resource_type, physical_identifier, row_quality) -%}
  {#- The `build_quality` that counts for a release row: the latest registration of its table (`physical_table_quality`),
      else the row's own. -#}
  {{ return((table_quality.get((physical_identifier or '').split('.')[-1]) if resource_type == 'model' else none) or row_quality or 'full') }}
{%- endmacro %}


{% macro promotion_guard_problems(rows, to_env, release_id, expected_fps, allow_unsealed, require_sealed, build_quality_index, sealed_at_index, table_quality={}) -%}
  {#- Returns a list of reasons the registry rows of one release (or environment) must not be
      promoted. Rows are `model_name, resource_type, fingerprint, ...`; the guard columns are read
      with `row_value`, so a row without them (older callers) counts as full and legacy. The latest
      registration of a table, in `table_quality` (`physical_table_quality`), decides over its release row. -#}
  {%- set problems = [] -%}

  {%- if expected_fps is string -%}
    {%- set expected_fps = fromjson(expected_fps) if expected_fps != '' else none -%}
  {%- endif -%}
  {%- if expected_fps is mapping -%}
    {%- set stale = [] -%}
    {%- for row in rows -%}
      {%- if row[0] not in expected_fps -%}
        {%- do stale.append(row[0] ~ ' (' ~ row[2] ~ ', not a virtual model of this project)') -%}
      {%- elif expected_fps[row[0]] != row[2] -%}
        {%- do stale.append(row[0] ~ ' (release ' ~ row[2] ~ ', ' ~ to_env ~ ' code ' ~ expected_fps[row[0]] ~ ')') -%}
      {%- endif -%}
    {%- endfor -%}
    {%- if stale | length > 0 -%}
      {%- do problems.append(
        "fingerprint differs from the " ~ to_env ~ " code for " ~ (stale | length) ~ " object(s): "
        ~ (stale | join(', ')) ~ ". They were built from different code or variables (e.g. a windowed build)."
      ) -%}
    {%- endif -%}
  {%- endif -%}

  {%- set partial = [] -%}
  {%- set tracked = namespace(value=false, sealed=false) -%}
  {%- for row in rows -%}
    {%- set quality = dbt_virtual.row_value(row, build_quality_index) -%}
    {%- if dbt_virtual.latest_quality(table_quality, row[1], row[3], quality) == 'partial' -%}
      {%- do partial.append(row[0]) -%}
    {%- endif -%}
    {%- if quality is not none -%}
      {%- set tracked.value = true -%}
    {%- endif -%}
    {%- if sealed_at_index is not none and dbt_virtual.row_value(row, sealed_at_index) is not none -%}
      {%- set tracked.sealed = true -%}
    {%- endif -%}
  {%- endfor -%}
  {%- if partial | length > 0 -%}
    {%- do problems.append(
      "built partially (windowed or `--empty` build, build_quality='partial'): " ~ (partial | sort | join(', '))
      ~ ". Rebuild without the window / `--empty`."
    ) -%}
  {%- endif -%}

  {%- if release_id != '' and sealed_at_index is not none and not allow_unsealed and not tracked.sealed -%}
    {%- if tracked.value -%}
      {%- do problems.append(
        "release " ~ release_id ~ " is not sealed: `dbt-virtual build --release` did not finish successfully for it."
        ~ " Re-run the build, or pass allow_unsealed=true (--allow-unsealed) after checking the tables yourself."
      ) -%}
    {%- elif require_sealed -%}
      {%- do problems.append(
        "release " ~ release_id ~ " has no seal (created before sealing existed). Verify its tables, then run"
        ~ " `dbt run-operation virtual_seal_release --args '{release_id: " ~ release_id ~ "}'`, or pass"
        ~ " require_sealed=false (--no-require-sealed)."
      ) -%}
    {%- endif -%}
  {%- endif -%}
  {{ return(problems) }}
{%- endmacro %}


{% macro partition_coverage_sql(cand_rel, base_rel) -%}
  {#- SQL returning the partition ids that `base_rel` has and `cand_rel` lacks; '' when unsupported. -#}
  {{ return(adapter.dispatch('partition_coverage_sql', 'dbt_virtual')(cand_rel, base_rel)) }}
{%- endmacro %}

{% macro bigquery__partition_coverage_sql(cand_rel, base_rel) -%}
  {#- `INFORMATION_SCHEMA.PARTITIONS` is dataset-qualified; both tables live in `physical_schema`. -#}
  SELECT b.partition_id
  FROM `{{ base_rel.database }}`.`{{ base_rel.schema }}`.INFORMATION_SCHEMA.PARTITIONS AS b
  WHERE b.table_name = '{{ base_rel.identifier }}'
    AND b.partition_id NOT IN ('__NULL__', '__UNPARTITIONED__')
    AND b.total_rows > 0
    AND NOT EXISTS (
      SELECT 1
      FROM `{{ cand_rel.database }}`.`{{ cand_rel.schema }}`.INFORMATION_SCHEMA.PARTITIONS AS c
      WHERE c.table_name = '{{ cand_rel.identifier }}'
        AND c.partition_id = b.partition_id
        AND c.total_rows > 0
    )
  ORDER BY b.partition_id
{%- endmacro %}

{% macro default__partition_coverage_sql(cand_rel, base_rel) -%}
  {{ return('') }}
{%- endmacro %}


{% macro partition_ranges(partition_ids) -%}
  {#- Collapses sorted partition ids into ranges: daily ids `YYYYMMDD` that follow each other become
      `YYYYMMDD..YYYYMMDD (n)`; other ids are listed as they are. -#}
  {%- set ranges = [] -%}
  {%- set current = namespace(start=none, end=none, count=0, last_date=none) -%}
  {%- for pid in partition_ids -%}
    {%- set pid = pid | string -%}
    {%- set date_value = none -%}
    {%- if pid | length == 8 and pid.isdigit() and modules is defined and modules.datetime is defined -%}
      {%- set date_value = modules.datetime.datetime.strptime(pid, '%Y%m%d') -%}
    {%- endif -%}
    {%- if current.start is not none and date_value is not none and current.last_date is not none
          and (date_value - current.last_date).days == 1 -%}
      {%- set current.end = pid -%}
      {%- set current.count = current.count + 1 -%}
      {%- set current.last_date = date_value -%}
    {%- else -%}
      {%- if current.start is not none -%}
        {%- do ranges.append(current.start if current.count == 1 else current.start ~ '..' ~ current.end ~ ' (' ~ current.count ~ ')') -%}
      {%- endif -%}
      {%- set current.start = pid -%}
      {%- set current.end = pid -%}
      {%- set current.count = 1 -%}
      {%- set current.last_date = date_value -%}
    {%- endif -%}
  {%- endfor -%}
  {%- if current.start is not none -%}
    {%- do ranges.append(current.start if current.count == 1 else current.start ~ '..' ~ current.end ~ ' (' ~ current.count ~ ')') -%}
  {%- endif -%}
  {{ return(ranges) }}
{%- endmacro %}


{% macro partition_is_before(partition_id, ignore_before) -%}
  {#- True when the partition id (YYYY, YYYYMM, YYYYMMDD, YYYYMMDDHH) is older than `ignore_before`
      (a date such as '2026-10-01'). Ids that are not calendar ids (integer ranges) are never ignored. -#}
  {%- set digits = (ignore_before | string) | replace('-', '') | replace(' ', '') | replace(':', '') -%}
  {%- set pid = partition_id | string -%}
  {%- if digits == '' or not pid.isdigit() or (pid | length) not in [4, 6, 8, 10] -%}
    {{ return(false) }}
  {%- endif -%}
  {{ return(pid < digits[:(pid | length)]) }}
{%- endmacro %}
