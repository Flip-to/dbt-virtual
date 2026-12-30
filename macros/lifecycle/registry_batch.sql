{#-
  DECISION(batched_registry_writes): registry rows are written once per run, in `on-run-end`.

  Per-model post-hooks used to run a `MERGE` into `_environments` and `INSERT`s into `_releases` /
  `_intervals` for every model. With `threads: 8-16` those mutating statements hit one unpartitioned
  BigQuery table concurrently: BigQuery runs at most 2 mutating DML statements per table at once,
  queues the rest and fails conflicting ones after retries ("Could not serialize access to table ...
  due to concurrent update"), failing a model whose table was already built. It also cost one extra
  job per model.

  In `registry_write_mode: batch` (default) the post-hook (`sync_env_view`) only creates/replaces the
  environment view, which must stay immediate because downstream models read it. The rows are NOT
  kept in a shared in-run buffer (dbt gives every node its own Jinja context, and what threads share,
  like `graph`, is a dbt internal: fit for a cache, not for rows that must not be lost). They are recomputed in `on-run-end` from `results` (which nodes succeeded),
  the node objects in `results` (alias = `<name>__<fingerprint>`, schema, config, compiled code) and
  vars, i.e. from data dbt already hands the hook. A failed node is not in the "success" set, so its
  pointer is not written.
-#}

{% macro registry_write_mode() -%}
  {#- `batch` (default) or `per_model` (`vars.dbt_virtual.registry_write_mode`). -#}
  {%- set mode = (dbt_virtual.get_config().get('registry_write_mode', 'batch') | string | trim | lower) -%}
  {%- if mode not in ['batch', 'per_model'] -%}
    {{ exceptions.raise_compiler_error("dbt-virtual: registry_write_mode must be 'batch' or 'per_model', got '" ~ mode ~ "'.") }}
  {%- endif -%}
  {{ return(mode) }}
{%- endmacro %}


{% macro flush_hook_defined() -%}
  {#- True when some project (root or package) defines an on-run-end hook calling `flush_registry`. -#}
  {%- if graph is defined and graph.nodes is defined -%}
    {%- for node in graph.nodes.values() -%}
      {%- if (dbt_virtual.node_attr(node, 'resource_type', '') | string) == 'operation' -%}
        {%- set code = dbt_virtual.node_attr(node, 'raw_code', '') or dbt_virtual.node_attr(node, 'raw_sql', '') or '' -%}
        {%- if 'flush_registry' in code -%}
          {{ return(true) }}
        {%- endif -%}
      {%- endif -%}
    {%- endfor -%}
  {%- endif -%}
  {{ return(false) }}
{%- endmacro %}


{% macro use_batched_registry() -%}
  {#-
    Whether post-hooks should leave registry writes to `flush_registry`. Batch mode without the
    on-run-end hook would silently lose every pointer, so it falls back to per-model writes and says so.
  -#}
  {%- if dbt_virtual.registry_write_mode() != 'batch' -%}
    {{ return(false) }}
  {%- endif -%}
  {%- if dbt_virtual.flush_hook_defined() -%}
    {{ return(true) }}
  {%- endif -%}
  {{ log("dbt-virtual WARNING: registry_write_mode is 'batch' but no on-run-end hook calls dbt_virtual.flush_registry(results); writing registry rows per model (slow, and concurrent DML on one BigQuery table can fail). Add `on-run-end: \"{{ dbt_virtual.flush_registry(results) }}\"` to dbt_project.yml or set registry_write_mode: per_model.", info=True) }}
  {{ return(false) }}
{%- endmacro %}


{% macro release_insert_sql(physical_schema, values) -%}
  {#- One multi-row INSERT into `_releases`; `values` are rendered `(...)` row tuples. -#}
  INSERT INTO {{ dbt_virtual.registry_relation(physical_schema, '_releases') }} (
    release_id, source_environment, target_environment, model_name, resource_type, dependency_tier,
    fingerprint, physical_identifier, routine_ddl_template, status, created_at, promoted_at, rolled_back_at,
    schema_key, build_quality
  ) VALUES
  {{ values | join(',\n') }}
{%- endmacro %}


{% macro collect_registry_rows(results, env_name, phys_schema) -%}
  {#-
    Registry rows for the virtual nodes in `results` that were built successfully:
    a list of dicts (`name`, `resource_type`, `fingerprint`, `physical_identifier`, `schema_key`,
    `tier`, `routine_ddl_template`, `location`, `node`).
  -#}
  {%- set rows = [] -%}
  {%- set routine_types = {'table_function': 'table_function', 'function': 'function', 'virtual_function': 'function', 'procedure': 'procedure'} -%}
  {%- set tiers = {'function': 1, 'table_function': 3, 'procedure': 4} -%}
  {%- for r in results -%}
    {%- set node = r.node -%}
    {%- set status = (r.status | string | lower) -%}
    {%- if (status == 'success' or status.endswith('.success'))
          and (dbt_virtual.node_attr(node, 'resource_type', '') | string) == 'model'
          and dbt_virtual.is_virtual_node(node) -%}
      {%- set node_cfg = dbt_virtual.node_attr(node, 'config', {}) -%}
      {%- set mat = dbt_virtual.node_attr(node_cfg, 'materialized', '') | string -%}
      {%- set name = dbt_virtual.node_attr(node, 'name', '') -%}
      {%- set alias = dbt_virtual.node_attr(node, 'alias', name) or name -%}
      {%- set schema_key = dbt_virtual.node_schema_key(node) -%}
      {#- Each location has its own registry and physical schema (see macros/routing/locations.sql). -#}
      {%- set node_loc = dbt_virtual.node_location(node) -%}
      {%- set node_phys = dbt_virtual.physical_schema_for(node_loc) -%}
      {%- if mat in ['table', 'incremental'] -%}
        {#- Same rule as `sync_env_view`: with CLI/env fingerprints, the one in the physical name; on a bare run, the run-time Merkle fingerprint. -#}
        {%- set fp_prefix = name ~ '__' -%}
        {%- if alias.startswith(fp_prefix) and name in dbt_virtual.get_precomputed_fps() -%}
          {%- set fp = alias[(fp_prefix | length):] -%}
        {%- else -%}
          {%- set fp = dbt_virtual.runtime_fingerprint(node) -%}
        {%- endif -%}
        {%- do rows.append({
          'name': name, 'resource_type': 'model', 'fingerprint': fp,
          'physical_identifier': node_phys ~ '.' ~ alias, 'schema_key': schema_key,
          'tier': 2, 'routine_ddl_template': none, 'location': node_loc, 'node': node
        }) -%}
      {%- elif mat in routine_types -%}
        {%- set routine_type = routine_types[mat] -%}
        {%- set target_rel = api.Relation.create(
          database=dbt_virtual.node_attr(node, 'database', target.database),
          schema=dbt_virtual.node_attr(node, 'schema', phys_schema),
          identifier=alias,
          type='view'
        ) -%}
        {%- set body = dbt_virtual.node_attr(node, 'compiled_code', '') or dbt_virtual.node_attr(node, 'compiled_sql', '') or '' -%}
        {%- set full_ddl = dbt_virtual.create_routine_ddl_sql(
          routine_type,
          target_rel | string,
          dbt_virtual.node_attr(node_cfg, 'parameters', ''),
          dbt_virtual.node_attr(node_cfg, 'returns', ''),
          body
        ) -%}
        {%- do rows.append({
          'name': name, 'resource_type': routine_type, 'fingerprint': dbt_virtual.get_fingerprint(node),
          'physical_identifier': target_rel.schema ~ '.' ~ target_rel.identifier, 'schema_key': schema_key,
          'tier': tiers[routine_type],
          'routine_ddl_template': dbt_virtual.env_placeholders_sql(full_ddl, env_name),
          'location': node_loc, 'node': node
        }) -%}
      {%- endif -%}
    {%- endif -%}
  {%- endfor -%}
  {{ return(rows) }}
{%- endmacro %}


{% macro write_registry_rows(rows, env_name, release_id, start_ts='', end_ts='', chunk_size=200, promoted=false) -%}
  {#- Writes `rows` (see `collect_registry_rows`) into the registry of each row's location. -#}
  {%- set by_location = {} -%}
  {%- for row in rows -%}
    {%- set loc_key = row.get('location') or '' -%}
    {%- if loc_key not in by_location -%}
      {%- do by_location.update({loc_key: []}) -%}
    {%- endif -%}
    {%- do by_location[loc_key].append(row) -%}
  {%- endfor -%}
  {%- for loc_key, loc_rows in by_location.items() -%}
    {%- do dbt_virtual.write_location_registry_rows(loc_rows, (loc_key or none), env_name, release_id, start_ts, end_ts, chunk_size, promoted) -%}
  {%- endfor -%}
{%- endmacro %}


{% macro write_location_registry_rows(rows, location, env_name, release_id, start_ts='', end_ts='', chunk_size=200, promoted=false) -%}
  {#- Per chunk: one MERGE (or DELETE+INSERT) into `_environments`, one INSERT into `_releases`
      and one into `_intervals`, all in `location`'s registry. -#}
  {%- set phys_schema = dbt_virtual.physical_schema_for(location) -%}
  {%- do dbt_virtual.ensure_registry(location) -%}
  {#- Judged against the registry as the build found it, before anything is written here. -#}
  {%- set registry = dbt_virtual.registry_before_write(phys_schema, rows | map(attribute='node') | list) -%}
  {%- set qualities = {} -%}
  {%- for row in rows -%}
    {%- do qualities.update({row['name']: dbt_virtual.object_build_quality(
      registry, row['node'], row['resource_type'], row['fingerprint'], row['physical_identifier']
    )}) -%}
  {%- endfor -%}
  {%- for chunk in rows | batch(chunk_size) -%}
    {%- set env_rows = [] -%}
    {%- set rebuilt_partial = [] -%}
    {%- for row in chunk -%}
      {%- if row['resource_type'] == 'model' and qualities[row['name']] == 'partial' and not dbt_virtual.appends_to_table(row['node']) -%}
        {%- do rebuilt_partial.append(row['physical_identifier'].split('.')[-1]) -%}
      {%- endif -%}
      {%- do env_rows.append({
        'name': row['name'], 'resource_type': row['resource_type'], 'fingerprint': row['fingerprint'],
        'physical_identifier': row['physical_identifier'], 'release_id': release_id, 'schema_key': row['schema_key'],
        'build_quality': qualities[row['name']]
      }) -%}
    {%- endfor -%}
    {%- do dbt_virtual.mark_tables_partial(phys_schema, rebuilt_partial) -%}
    {%- do dbt_virtual.exec_ddl_dml(dbt_virtual.upsert_environment_pointers_sql(phys_schema, env_name, env_rows)) -%}

    {%- if release_id != '' -%}
      {%- set values = [] -%}
      {%- for row in chunk -%}
        {%- do values.append(
          "(" ~ dbt_virtual.sql_string_literal(release_id) ~ ", " ~ dbt_virtual.sql_string_literal(env_name)
          ~ ", NULL, " ~ dbt_virtual.sql_string_literal(row['name']) ~ ", " ~ dbt_virtual.sql_string_literal(row['resource_type'])
          ~ ", " ~ row['tier'] ~ ", " ~ dbt_virtual.sql_string_literal(row['fingerprint'])
          ~ ", " ~ dbt_virtual.sql_string_literal(row['physical_identifier']) ~ ", "
          ~ (dbt_virtual.sql_string_literal(row['routine_ddl_template']) if row['routine_ddl_template'] is not none else 'NULL')
          ~ ", 'candidate', " ~ dbt_virtual.current_timestamp_sql() ~ ", NULL, NULL, "
          ~ dbt_virtual.sql_nullable_literal(row['schema_key']) ~ ", '" ~ qualities[row['name']] ~ "')"
        ) -%}
      {%- endfor -%}
      {#- Idempotent: a re-run (or a project that also lists `flush_registry` in its own on-run-end)
          replaces this release's still-`candidate` rows for these versions instead of duplicating them. The rows of
          their other versions leave the release (`supersede_rows_sql`), unless it was `promoted`: then the new ones do
          (`leave_promoted_release`).
          `expired` rows are those of an environment `drop-env` removed and this build reopened. -#}
      {%- set versions = [] -%}
      {%- set other_versions = [] -%}
      {%- for row in chunk -%}
        {%- do versions.append([row['name'], row['fingerprint']]) -%}
        {%- do other_versions.append("(model_name = " ~ dbt_virtual.sql_string_literal(row['name']) ~ " AND fingerprint != " ~ dbt_virtual.sql_string_literal(row['fingerprint']) ~ ")") -%}
      {%- endfor -%}
      {%- set supersede = [] if promoted else [dbt_virtual.supersede_rows_sql(phys_schema, release_id, env_name,
        "status IN ('candidate', 'expired') AND (" ~ (other_versions | join(' OR ')) ~ ")")] -%}
      {%- do dbt_virtual.exec_atomic(supersede + [
        "DELETE FROM " ~ dbt_virtual.registry_relation(phys_schema, '_releases')
        ~ " WHERE release_id = " ~ dbt_virtual.sql_string_literal(release_id)
        ~ " AND source_environment = " ~ dbt_virtual.sql_string_literal(env_name)
        ~ " AND status IN ('candidate', 'expired') AND (" ~ (dbt_virtual.version_conditions(versions) | join(' OR ')) ~ ")",
        dbt_virtual.release_insert_sql(phys_schema, values)
      ]) -%}
    {%- endif -%}

    {%- if start_ts != '' and end_ts != '' -%}
      {%- set interval_values = [] -%}
      {%- for row in chunk -%}
        {%- if row['resource_type'] == 'model' and not (row.get('node') and dbt_virtual.records_days(row['node'])) -%}
          {%- do interval_values.append(
            "(" ~ dbt_virtual.sql_string_literal(row['name']) ~ ", " ~ dbt_virtual.sql_string_literal(row['fingerprint'])
            ~ ", " ~ dbt_virtual.sql_string_literal(row['physical_identifier']) ~ ", " ~ dbt_virtual.sql_string_literal(start_ts)
            ~ ", " ~ dbt_virtual.sql_string_literal(end_ts) ~ ", " ~ dbt_virtual.current_timestamp_sql() ~ ")"
          ) -%}
        {%- endif -%}
      {%- endfor -%}
      {%- if (interval_values | length) > 0 -%}
        {%- do dbt_virtual.exec_sql_statement(
          "INSERT INTO " ~ dbt_virtual.registry_relation(phys_schema, '_intervals')
          ~ " (model_name, fingerprint, physical_identifier, start_ts, end_ts, recorded_at) VALUES\n"
          ~ (interval_values | join(',\n'))
        ) -%}
      {%- endif -%}
    {%- endif -%}
  {%- endfor -%}
{%- endmacro %}


{% macro release_materializations() -%}
  {{ return(['table', 'incremental', 'view', 'table_function', 'function', 'virtual_function', 'procedure']) }}
{%- endmacro %}


{% macro snapshot_models_map() -%}
  {#- Current virtual nodes as `{name: {fingerprint, materialized}}`, from the graph and `_dbt_virtual_fps`. -#}
  {%- set fps = dbt_virtual.get_precomputed_fps() -%}
  {%- set out = {} -%}
  {%- if graph is defined and graph.nodes is defined -%}
    {%- for node in graph.nodes.values() -%}
      {%- if (dbt_virtual.node_attr(node, 'resource_type', '') | string) == 'model' and dbt_virtual.is_virtual_node(node) -%}
        {%- set name = dbt_virtual.node_attr(node, 'name', '') -%}
        {%- do out.update({name: {
          'fingerprint': fps.get(name, ''),
          'materialized': dbt_virtual.node_attr(dbt_virtual.node_attr(node, 'config', {}), 'materialized', '') | string
        }}) -%}
      {%- endif -%}
    {%- endfor -%}
  {%- endif -%}
  {{ return(out) }}
{%- endmacro %}


{% macro flush_registry(results=none) -%}
  {#- `on-run-end` hook: registers what this run built, then releases its table leases (in this order: a
      build waiting for a lease must find the registry rows). A second call in one run (a project that also lists
      it) finds everything done. -#}
  {%- if execute and results is not none
        and (flags.WHICH is not defined or flags.WHICH in ['run', 'build', 'retry'])
        and dbt_virtual.get_config().get('enabled', true)
        and not dbt_virtual.this_run().get('flushed') -%}
    {%- set incrementals = dbt_virtual.selected_virtual_incrementals() -%}
    {%- do dbt_virtual.leave_vars_for_retry(incrementals, results) -%}
    {#- DECISION(run_leases_for_interval_tables): a table whose lease a newer run took belongs to that run. -#}
    {%- set lost = dbt_virtual.interval_tables_lost_by_this_run(incrementals) -%}
    {%- set mine = [] -%}
    {%- for node in incrementals if dbt_virtual.node_attr(node, 'alias', '') not in lost -%}
      {%- do mine.append(node) -%}
    {%- endfor -%}
    {%- set own_results = [] -%}
    {%- set taken = [] -%}
    {%- for r in results -%}
      {%- if (lost | length) > 0 and dbt_virtual.node_attr(r.node, 'alias', '') in lost -%}
        {%- if (r.status | string | lower).split('.')[-1] == 'success' -%}
          {%- do taken.append(dbt_virtual.node_attr(r.node, 'name', '')) -%}
        {%- endif -%}
      {%- else -%}
        {%- do own_results.append(r) -%}
      {%- endif -%}
    {%- endfor -%}
    {%- set blocked = dbt_virtual.flush_registry_rows(own_results, complete=(lost | length) == 0, taken=taken) -%}
    {%- do dbt_virtual.record_intervals(own_results) -%}
    {%- do dbt_virtual.drop_unfinished_tables(mine, results) -%}
    {%- do dbt_virtual.release_build_leases(incrementals) -%}
    {%- do dbt_virtual.this_run().update({'flushed': true}) -%}
    {%- if (taken | length) > 0 -%}
      {#- dbt would report success, and the CLI would seal the release. -#}
      {{ exceptions.raise_compiler_error(
        "dbt-virtual: a newer run took over the table(s) of " ~ (taken | sort | join(', ')) ~ " after this run wrote them. "
        ~ "They were not registered by this run.") }}
    {%- endif -%}
    {#- Only now: the leases are given back. -#}
    {%- set changed = dbt_virtual.this_run().get('left_promoted_release') -%}
    {%- if changed -%}
      {{ exceptions.raise_compiler_error(
        "dbt-virtual: release " ~ var('_dbt_virtual_release', '') ~ " is promoted, without the versions this run built of " ~ (changed | join(', '))
        ~ ". A rollback to it restores what it holds. They are not in the release. Build them under a new `--release`.") }}
    {%- endif -%}
    {%- do dbt_virtual.stop_unsealed(blocked, dbt_virtual.get_current_env(), var('_dbt_virtual_release', '')) -%}
  {%- endif -%}
  {{ return('') }}
{%- endmacro %}


{% macro leave_vars_for_retry(incrementals, results) -%}
  {#- dbt saves the vars in `run_results.json` after on-run-end, and `dbt retry` starts from them. This run gives
      its leases back, so nothing counts as handled any more, and the retry must lease and seed the
      incrementals that failed or were skipped. A partly successful microbatch model is left out: its retry
      runs only the failed batches, so its table must not be taken for a leftover and dropped. -#}
  {%- set handled = var('_dbt_virtual_seeded', none) -%}
  {%- set retry = var('_dbt_virtual_retry', none) -%}
  {%- if handled is not none -%}
    {%- do handled.clear() -%}
  {%- endif -%}
  {%- if retry is not none -%}
    {%- set failed = [] -%}
    {%- for r in results if (r.status | string | lower).split('.')[-1] in ['error', 'skipped'] -%}
      {%- do failed.append(dbt_virtual.node_attr(r.node, 'unique_id', '')) -%}
    {%- endfor -%}
    {%- do retry.clear() -%}
    {%- for node in incrementals if dbt_virtual.node_attr(node, 'unique_id', '') in failed -%}
      {%- do retry.append(dbt_virtual.node_attr(node, 'name', '')) -%}
    {%- endfor -%}
  {%- endif -%}
{%- endmacro %}


{% macro flush_registry_rows(results=none, complete=true, taken=[]) -%}
  {#-
    Body of `flush_registry`: writes the registry rows of every virtual node that built successfully in ONE `_environments`
    MERGE and one INSERT each for `_releases` and `_intervals`, instead of DML per model post-hook.
    Then, when `dbt-virtual build` asked for it (`_dbt_virtual_snapshot`) and nothing failed, completes
    the release with the objects this run did not build (`virtual_snapshot_release`); never with `complete=false`.
    When `registry_write_mode` is `per_model` the post-hooks have written the rows; the rest is the same.
    What this run added to a promoted release leaves it, and the release is not completed: the names go to
    `this_run()['left_promoted_release']`, for `flush_registry` to raise. `taken`: built, but a newer run has the table.
    Returns the names that kept the release from being sealed.
  -#}
  {#- Companion state is repaired in both registry write modes. -#}
  {%- do dbt_virtual.companion_repair_failed(results, dbt_virtual.get_current_env()) -%}
  {%- set env_name = dbt_virtual.get_current_env() -%}
  {%- set phys_schema = dbt_virtual.get_config().get('physical_schema') -%}
  {%- set release_id = var('_dbt_virtual_release', '') -%}
  {%- set rows = dbt_virtual.collect_registry_rows(results, env_name, phys_schema) if dbt_virtual.registry_write_mode() == 'batch' else [] -%}
  {%- set written = [] -%}
  {%- for row in rows -%}
    {%- do written.append([row['name'], row['fingerprint']]) -%}
  {%- endfor -%}
  {%- set release = dbt_virtual.added_to_promoted_release(release_id, env_name, written) -%}
  {%- set changed = release['added'] | map(attribute=0) | unique | sort | list -%}
  {%- do dbt_virtual.this_run().update({'left_promoted_release': changed}) -%}
  {%- if (rows | length) > 0 -%}
    {{ log("dbt-virtual: registering " ~ (rows | length) ~ " object(s) in " ~ phys_schema ~ " (env=" ~ env_name ~ ", batched).", info=True) }}
    {%- do dbt_virtual.write_registry_rows(rows, env_name, release_id, var('_dbt_virtual_start', ''), var('_dbt_virtual_end', ''), promoted=release['promoted']) -%}
  {%- endif -%}

  {%- set built = [] -%}
  {%- set failed = [] -%}
  {%- for r in results -%}
    {%- set status = (r.status | string | lower).split('.')[-1] -%}
    {%- if status == 'success' -%}
      {%- do built.append(dbt_virtual.node_attr(r.node, 'name', '')) -%}
    {#- `partial success`: a microbatch model with failed batches. -#}
    {%- elif status in ['error', 'fail', 'partial success', 'partialsuccess'] -%}
      {%- do failed.append(r) -%}
    {%- endif -%}
  {%- endfor -%}
  {%- set names = dbt_virtual.failed_objects(failed, results) if failed else [] -%}

  {%- if var('_dbt_virtual_snapshot', false) and release_id != '' -%}
    {%- if (failed | length) > 0 or not complete -%}
      {#- The seal of a promoted release covers the versions it held: only their failure takes it. -#}
      {%- set held = [] -%}
      {%- for name in names + taken if [name, dbt_virtual.get_precomputed_fps().get(name)] in release['held'] -%}
        {%- do held.append(name) -%}
      {%- endfor -%}
      {%- set unseal = held or not release['promoted'] -%}
      {%- if unseal -%}
        {%- do dbt_virtual.unseal_release(release_id, env_name) -%}
      {%- endif -%}
      {%- do dbt_virtual.mark_failed(names, release_id, env_name) -%}
      {%- do dbt_virtual.clear_failed(dbt_virtual.built_and_tested(results) | reject('in', names) | list, env_name) -%}
      {#- For `dbt retry`, which starts from this run's vars and may run only the test that failed. -#}
      {%- if var('_dbt_virtual_failed', none) is not none -%}
        {%- do var('_dbt_virtual_failed').extend(names) -%}
      {%- endif -%}
      {{ log("dbt-virtual: " ~ (((failed | length) ~ " node(s) failed") if failed else "a newer run took over a table") ~ "; release " ~ release_id ~ (" is not completed, and stays unsealed until a build of it succeeds." if unseal else " was promoted, and keeps the versions it had."), info=True) }}
    {%- else -%}
      {#- What an earlier run failed is in the list: this one retried all of it. -#}
      {%- do dbt_virtual.clear_failed(((var('_dbt_virtual_failed', none) or []) | list) + built, env_name) -%}
      {%- if not changed -%}
        {{ return(dbt_virtual.virtual_snapshot_release(env=env_name, release_id=release_id, models_json=dbt_virtual.snapshot_models_map())) }}
      {%- endif -%}
    {%- endif -%}
  {%- endif -%}
  {#- Last: a version marked `failed` keeps the mark under `<release>:superseded`, so no other release is sealed with it. -#}
  {%- do dbt_virtual.leave_promoted_release(release_id, env_name, release['added']) -%}
  {{ return([]) }}
{%- endmacro %}


{% macro built_and_tested(results) -%}
  {#- Names of the models this run built and whose tests all passed. A failed run can have skipped some tests. -#}
  {%- set ok = [] -%}
  {%- for r in results if (r.status | string | lower).split('.')[-1] in ['success', 'pass', 'warn'] -%}
    {%- do ok.append(dbt_virtual.node_attr(r.node, 'unique_id', '')) -%}
  {%- endfor -%}
  {%- set untested = [] -%}
  {%- for uid, node in graph.nodes.items() if uid not in ok and (dbt_virtual.node_attr(node, 'resource_type', '') | string) == 'test' -%}
    {%- do untested.extend(dbt_virtual.node_attr(dbt_virtual.node_attr(node, 'depends_on', {}), 'nodes', []) | list) -%}
  {%- endfor -%}
  {%- set names = [] -%}
  {%- for uid in ok if uid not in untested and uid in graph.nodes
        and (dbt_virtual.node_attr(graph.nodes[uid], 'resource_type', '') | string) == 'model' -%}
    {%- do names.append(dbt_virtual.node_attr(graph.nodes[uid], 'name', '')) -%}
  {%- endfor -%}
  {{ return(names) }}
{%- endmacro %}


{% macro failed_objects(failed, results) -%}
  {#- Names of the models that failed or whose tests did. A test of several models counts for those this
      run built; a retry of only the test, for those the first run counted. -#}
  {%- set earlier = var('_dbt_virtual_failed', none) or [] -%}
  {%- set built = [] -%}
  {%- for r in results if (r.status | string | lower).split('.')[-1] == 'success' -%}
    {%- do built.append(dbt_virtual.node_attr(r.node, 'unique_id', '')) -%}
  {%- endfor -%}
  {%- set names = [] -%}
  {%- for r in failed -%}
    {%- if (dbt_virtual.node_attr(r.node, 'resource_type', '') | string) == 'model' -%}
      {%- do names.append(dbt_virtual.node_attr(r.node, 'name', '')) -%}
    {%- else -%}
      {%- set parents = dbt_virtual.node_attr(dbt_virtual.node_attr(r.node, 'depends_on', {}), 'nodes', []) | list -%}
      {%- set tested = [] -%}
      {%- for uid in (parents | select('in', built) | list) or parents if uid in graph.nodes -%}
        {%- do tested.append(dbt_virtual.node_attr(graph.nodes[uid], 'name', '')) -%}
      {%- endfor -%}
      {%- set retried = (tested | select('in', earlier) | list) if parents | select('in', built) | list | length == 0 else [] -%}
      {%- do names.extend(retried or tested) -%}
    {%- endif -%}
  {%- endfor -%}
  {{ return(names | unique | list) }}
{%- endmacro %}


{% macro run_start() -%}
  {#-
    `on-run-start` hook for the CLI: refuses changed code or a new object for a promoted release (`stop_if_promoted`, when
    `_dbt_virtual_snapshot` is set), then leases and seeds the selected new incremental models (when
    `_dbt_virtual_seeded` is set, even to an empty list) and syncs the views of REUSE models (`_dbt_virtual_reuse`,
    `{name: fingerprint}`), so `build` needs no separate `dbt run-operation` (each one parses the project).
    With `_dbt_virtual_release` alone (`dbt build` by hand) it only reads the release, for the check at the end
    (`added_to_promoted_release`). No-op unless one of those vars is set.
  -#}
  {%- if not execute or (flags.WHICH is defined and flags.WHICH not in ['run', 'build', 'retry']) -%}
    {{ return('') }}
  {%- endif -%}
  {%- do dbt_virtual.stop_if_promoted() -%}
  {%- do dbt_virtual.acquire_run_leases() -%}
  {#- Seeding first, for every selected incremental and not only the planned ones: it stops the run when another build holds a table, before any view is re-pointed. -#}
  {%- if var('_dbt_virtual_seeded', none) is not none -%}
    {%- do dbt_virtual.seed_incremental_clones() -%}
  {%- endif -%}
  {%- do dbt_virtual.prepare_intervals() -%}
  {%- set reuse = var('_dbt_virtual_reuse', {}) -%}
  {%- if reuse -%}
    {%- do dbt_virtual.virtual_sync_reused_views(env=dbt_virtual.get_current_env(), release_id=var('_dbt_virtual_release', ''), models_json=reuse) -%}
  {%- endif -%}
  {{ return('') }}
{%- endmacro %}


{% macro virtual_finalize_plan(env='staging', release_id='', reuse={}, snapshot=false) -%}
  {#-
    run-operation for a plan with nothing to build (`dbt build` of an empty selection parses the
    project and then runs no hooks): refuses changed code or a new object for a promoted release, syncs REUSE views, then completes
    the release.
  -#}
  {%- do dbt_virtual.stop_if_promoted(release_id, snapshot) -%}
  {%- if reuse -%}
    {%- do dbt_virtual.virtual_sync_reused_views(env=env, release_id=release_id, models_json=reuse) -%}
  {%- endif -%}
  {%- if snapshot and release_id != '' -%}
    {%- set blocked = dbt_virtual.virtual_snapshot_release(env=env, release_id=release_id, models_json=dbt_virtual.snapshot_models_map()) -%}
    {%- do dbt_virtual.stop_unsealed(blocked, env, release_id) -%}
  {%- endif -%}
{%- endmacro %}
