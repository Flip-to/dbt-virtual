{#-
  DECISION(interval_days_are_recorded_around_the_run): `_intervals` is the record of which days a tracked
  `interval` table holds (spec `docs/specs/20261229_interval_tracking.md`, section 2). Nothing reads it to
  decide yet.

  Rows of one physical table, told apart by `origin`:
    tracked    the marker: this table's days are recorded (no dates).
    built      days [start_ts, end_ts) a run of this package wrote; `recorded_at` is when.
    inherited  days that came with a clone of another table.
    pending    days the run `run_id` is writing now. Removed or turned into `built` in on-run-end.
  Rows without an `origin` are the older `--start` / `--end` notes and are never read.

  Days are removed in on-run-start and added in on-run-end, so a run that stops in between leaves days
  missing, never days too many.
-#}

{% macro interval_var_names() -%}
  {#- `vars.dbt_virtual.interval_vars: {start: ..., end: ...}`, or none: no days are recorded. -#}
  {%- set names = dbt_virtual.get_config().get('interval_vars') -%}
  {%- if not names -%}
    {{ return(none) }}
  {%- endif -%}
  {%- if names is not mapping or not names.get('start') or not names.get('end') -%}
    {{ exceptions.raise_compiler_error("dbt-virtual: interval_vars needs `start` and `end`, the names of the vars that carry the window.") }}
  {%- endif -%}
  {{ return(names) }}
{%- endmacro %}


{% macro interval_declaration(node) -%}
  {%- set config = dbt_virtual.node_attr(node, 'config', {}) -%}
  {%- set meta = dbt_virtual.node_attr(config, 'meta', {}) or dbt_virtual.node_attr(node, 'meta', {}) or {} -%}
  {{ return((meta.get('dbt_virtual') or {}).get('interval')) }}
{%- endmacro %}


{% macro virtual_ancestors(node) -%}
  {#- {'virtual': the nearest virtual ancestors, up to and including `interval` ones, 'outside': true when some
      ancestor model or snapshot is not built by dbt-virtual, however far up}. Ephemeral models are SQL of
      their children; seeds and sources are not models. -#}
  {%- set found = [] -%}
  {%- set outside = namespace(any=false) -%}
  {%- set seen = [] -%}
  {%- set todo = [] -%}
  {%- for uid in (dbt_virtual.node_attr(dbt_virtual.node_attr(node, 'depends_on', {}), 'nodes', []) or []) -%}
    {%- do todo.append([uid, true]) -%}
  {%- endfor -%}
  {%- for _ in range(100000) if todo -%}
    {%- set item = todo.pop() -%}
    {%- set uid = item[0] -%}
    {%- set parent = graph.nodes.get(uid) -%}
    {%- if parent is not none and uid not in seen -%}
      {%- set kind = dbt_virtual.node_attr(parent, 'resource_type', '') | string -%}
      {%- set ephemeral = dbt_virtual.node_attr(dbt_virtual.node_attr(parent, 'config', {}), 'materialized', '') == 'ephemeral' -%}
      {%- if kind == 'snapshot' or (kind == 'model' and not ephemeral and not dbt_virtual.is_virtual_node(parent)) -%}
        {%- set outside.any = true -%}
      {%- elif kind == 'model' -%}
        {%- do seen.append(uid) -%}
        {%- set direct = item[1] -%}
        {%- if not ephemeral and direct -%}
          {%- do found.append(parent) -%}
          {%- set direct = dbt_virtual.interval_declaration(parent) is none -%}
        {%- endif -%}
        {%- for up in (dbt_virtual.node_attr(dbt_virtual.node_attr(parent, 'depends_on', {}), 'nodes', []) or []) -%}
          {%- do todo.append([up, direct]) -%}
        {%- endfor -%}
      {%- endif -%}
    {%- endif -%}
  {%- endfor -%}
  {{ return({'virtual': found, 'outside': outside.any}) }}
{%- endmacro %}


{% macro records_days(node) -%}
  {#- Below a model that dbt-virtual does not build, nothing knows what that model held. -#}
  {%- if dbt_virtual.interval_var_names() is none or dbt_virtual.interval_declaration(node) is none
        or not dbt_virtual.is_virtual_node(node)
        or dbt_virtual.node_attr(dbt_virtual.node_attr(node, 'config', {}), 'materialized', '') != 'incremental' -%}
    {{ return(false) }}
  {%- endif -%}
  {{ return(not dbt_virtual.virtual_ancestors(node)['outside']) }}
{%- endmacro %}


{% macro tracks_table(node) -%}
  {#- True when the table this run writes for `node` has its days recorded. Its days, not `build_quality`,
      say what it holds. -#}
  {%- if not dbt_virtual.records_days(node) -%}
    {{ return(false) }}
  {%- endif -%}
  {%- set identifier = dbt_virtual.interval_table_of(node)[1] -%}
  {%- set rows = dbt_virtual.interval_rows(dbt_virtual.physical_schema_for_node(node), [identifier]).get(identifier, []) -%}
  {{ return(rows | selectattr('origin', 'equalto', 'tracked') | list | length > 0) }}
{%- endmacro %}


{% macro parse_day(value, round_up) -%}
  {#- `YYYY-MM-DD` of a window bound. A time of day is not a whole day: the start moves to the next day,
      the end drops it. -#}
  {%- set s = value | string | trim -%}
  {%- if s | length == 8 and s.isdigit() -%}
    {%- set s = s[:4] ~ '-' ~ s[4:6] ~ '-' ~ s[6:] -%}
  {%- endif -%}
  {%- set day = modules.datetime.date.fromisoformat(s[:10]) -%}
  {%- set time = s[10:].replace('T', '').replace(' ', '').replace('Z', '').replace('+00:00', '') -%}
  {%- if round_up and time.replace(':', '').replace('.', '').replace('0', '') != '' -%}
    {%- set day = day + modules.datetime.timedelta(days=1) -%}
  {%- endif -%}
  {{ return(day.isoformat()) }}
{%- endmacro %}


{% macro interval_window() -%}
  {#- [start, end) from the vars that carry it, or none when neither is set. -#}
  {%- set names = dbt_virtual.interval_var_names() -%}
  {%- set start = var(names['start'], none) -%}
  {%- set end = var(names['end'], none) -%}
  {%- set has_start = start is not none and start | string != '' -%}
  {%- set has_end = end is not none and end | string != '' -%}
  {%- if not has_start and not has_end -%}
    {{ return(none) }}
  {%- endif -%}
  {%- if not (has_start and has_end) -%}
    {{ exceptions.raise_compiler_error("dbt-virtual: set both '" ~ names['start'] ~ "' and '" ~ names['end'] ~ "', or neither.") }}
  {%- endif -%}
  {{ return([dbt_virtual.parse_day(start, true), dbt_virtual.parse_day(end, false)]) }}
{%- endmacro %}


{% macro subtract_days(range, start, end) -%}
  {#- `range` [a, b) without [start, end): a list of 0 to 2 ranges. Days are ISO strings, which sort as days. -#}
  {%- set a = range[0] -%}
  {%- set b = range[1] -%}
  {%- if b <= start or a >= end -%}
    {{ return([[a, b]]) }}
  {%- endif -%}
  {%- set rest = [] -%}
  {%- if a < start -%}{%- do rest.append([a, start]) -%}{%- endif -%}
  {%- if b > end -%}{%- do rest.append([end, b]) -%}{%- endif -%}
  {{ return(rest) }}
{%- endmacro %}


{% macro merge_days(ranges) -%}
  {%- set merged = [] -%}
  {%- for r in ranges | sort -%}
    {%- if merged and r[0] <= merged[-1][1] -%}
      {%- set last = merged.pop() -%}
      {%- do merged.append([last[0], [last[1], r[1]] | max]) -%}
    {%- else -%}
      {%- do merged.append([r[0], r[1]]) -%}
    {%- endif -%}
  {%- endfor -%}
  {{ return(merged) }}
{%- endmacro %}


{% macro intersect_days(left, right) -%}
  {%- set found = [] -%}
  {%- for l in left -%}
    {%- for r in right -%}
      {%- set a = [l[0], r[0]] | max -%}
      {%- set b = [l[1], r[1]] | min -%}
      {%- if a < b -%}{%- do found.append([a, b]) -%}{%- endif -%}
    {%- endfor -%}
  {%- endfor -%}
  {{ return(dbt_virtual.merge_days(found)) }}
{%- endmacro %}


{% macro days_a_child_can_use(parent_ranges, parent_start, lookback) -%}
  {#- The child's days that read only days the parent holds, from `lookback` days before to the day itself.
      Days before the parent's own start are not required. -#}
  {%- set usable = [['0001-01-01', parent_start]] -%}
  {%- for r in dbt_virtual.merge_days(parent_ranges) -%}
    {%- set first = r[0] -%}
    {%- if first > parent_start -%}
      {%- set first = (modules.datetime.date.fromisoformat(first) + modules.datetime.timedelta(days=lookback)).isoformat() -%}
    {%- endif -%}
    {%- if first < r[1] -%}{%- do usable.append([first, r[1]]) -%}{%- endif -%}
  {%- endfor -%}
  {{ return(dbt_virtual.merge_days(usable)) }}
{%- endmacro %}


{% macro interval_rows(phys_schema, tables, database=none) -%}
  {#- {physical identifier: [rows]} of the rows with an `origin`. -#}
  {%- set literals = [] -%}
  {%- for table in tables -%}
    {%- do literals.append(dbt_virtual.sql_string_literal(table)) -%}
  {%- endfor -%}
  {%- set found = {} -%}
  {%- if literals | length == 0 -%}
    {{ return(found) }}
  {%- endif -%}
  {%- set rows = run_query(
    "SELECT physical_identifier, origin, start_ts, end_ts, CAST(recorded_at AS " ~ ('STRING' if target.type in ['bigquery', 'databricks'] else 'VARCHAR') ~ "), model_name, fingerprint, run_id, table_created_at FROM "
    ~ dbt_virtual.registry_relation(phys_schema, '_intervals', database)
    ~ " WHERE origin IS NOT NULL AND physical_identifier IN (" ~ (literals | join(', ')) ~ ")"
    ~ " ORDER BY physical_identifier, start_ts") -%}
  {%- for r in (rows.rows if rows else []) -%}
    {%- if r[0] not in found -%}
      {%- do found.update({r[0]: []}) -%}
    {%- endif -%}
    {%- do found[r[0]].append({'origin': r[1], 'start': r[2], 'end': r[3], 'recorded_at': r[4], 'model': r[5], 'fingerprint': r[6], 'run_id': r[7], 'created_at': r[8]}) -%}
  {%- endfor -%}
  {{ return(found) }}
{%- endmacro %}


{% macro interval_value_sql(model_name, fingerprint, identifier, row) -%}
  {#- One `VALUES` tuple of `_intervals`; `row` has `origin`, `start`, `end`, `recorded_at` (none: now),
      `created_at` and `run_id`. -#}
  {%- set recorded = ('CAST(' ~ dbt_virtual.sql_string_literal(row['recorded_at']) ~ ' AS TIMESTAMP)')
    if row.get('recorded_at') else dbt_virtual.current_timestamp_sql() -%}
  {{ return("(" ~ dbt_virtual.sql_string_literal(model_name) ~ ", " ~ dbt_virtual.sql_string_literal(fingerprint)
    ~ ", " ~ dbt_virtual.sql_string_literal(identifier) ~ ", " ~ dbt_virtual.sql_string_literal(row.get('start') or '')
    ~ ", " ~ dbt_virtual.sql_string_literal(row.get('end') or '') ~ ", " ~ recorded
    ~ ", " ~ dbt_virtual.sql_string_literal(row['origin']) ~ ", " ~ dbt_virtual.sql_nullable_literal(row.get('created_at'))
    ~ ", " ~ dbt_virtual.sql_nullable_literal(row.get('run_id')) ~ ")") }}
{%- endmacro %}


{% macro write_interval_rows(phys_schema, delete_where, values) -%}
  {%- set table = dbt_virtual.registry_relation(phys_schema, '_intervals') -%}
  {%- set statements = [] -%}
  {%- if delete_where -%}
    {%- do statements.append("DELETE FROM " ~ table ~ " WHERE " ~ delete_where) -%}
  {%- endif -%}
  {%- if values -%}
    {%- do statements.append(
      "INSERT INTO " ~ table ~ " (model_name, fingerprint, physical_identifier, start_ts, end_ts, recorded_at, origin, table_created_at, run_id) VALUES\n"
      ~ (values | join(',\n'))) -%}
  {%- endif -%}
  {%- if statements -%}
    {%- do dbt_virtual.exec_atomic(statements) -%}
  {%- endif -%}
{%- endmacro %}


{% macro identifiers_sql(identifiers) -%}
  {%- set literals = [] -%}
  {%- for identifier in identifiers -%}
    {%- do literals.append(dbt_virtual.sql_string_literal(identifier)) -%}
  {%- endfor -%}
  {{ return("physical_identifier IN (" ~ (literals | join(', ')) ~ ")") }}
{%- endmacro %}


{% macro interval_table_of(node) -%}
  {#- (relation, `schema.table` as the registry names it) of the table this run writes for `node`. -#}
  {%- set name = dbt_virtual.node_attr(node, 'name', '') -%}
  {%- set phys_schema = dbt_virtual.physical_schema_for_node(node) -%}
  {%- set relation = api.Relation.create(
    database=dbt_virtual.node_attr(node, 'database', target.database),
    schema=dbt_virtual.node_attr(node, 'schema', phys_schema),
    identifier=dbt_virtual.node_attr(node, 'alias', name), type='table') -%}
  {{ return([relation, phys_schema ~ '.' ~ relation.identifier]) }}
{%- endmacro %}


{% macro node_fingerprint_of_alias(node) -%}
  {%- set name = dbt_virtual.node_attr(node, 'name', '') -%}
  {%- set alias = dbt_virtual.node_attr(node, 'alias', name) -%}
  {{ return(alias[((name ~ '__') | length):] if alias.startswith(name ~ '__') else '') }}
{%- endmacro %}


{% macro interval_writers() -%}
  {#- The persistent environments in the order in which they own a table: `vars.dbt_virtual.interval_writers`, then
      the base environment and the other environments of `env_schemas` that it does not name. -#}
  {%- set cfg = dbt_virtual.get_config() -%}
  {%- set listed = cfg.get('interval_writers') -%}
  {%- if listed is not none and (listed is string or listed is mapping or listed is not sequence) -%}
    {{ exceptions.raise_compiler_error("dbt-virtual: vars.dbt_virtual.interval_writers must be a list of environment names, not " ~ listed) }}
  {%- endif -%}
  {%- set writers = [] -%}
  {%- for env in (listed or []) + [cfg.get('base_environment', 'prod')] + ((cfg.get('env_schemas', {}) or {}).keys() | list) -%}
    {%- if env not in writers -%}
      {%- do writers.append(env) -%}
    {%- endif -%}
  {%- endfor -%}
  {{ return(writers) }}
{%- endmacro %}


{% macro table_writers(phys_schema, identifiers) -%}
  {#- {table: environment that may write it} for the tables that a persistent environment uses: its pointer, or a
      release promoted to it that it can roll back to. A table that no persistent environment uses is absent. -#}
  {%- set writers = dbt_virtual.interval_writers() -%}
  {%- set literals = [] -%}
  {%- for identifier in identifiers -%}
    {%- do literals.append(dbt_virtual.sql_string_literal(identifier)) -%}
  {%- endfor -%}
  {%- set among = " IN (" ~ (literals | join(', ')) ~ ")" -%}
  {%- set sql = "SELECT physical_identifier, environment FROM " ~ dbt_virtual.registry_relation(phys_schema, '_environments')
    ~ " WHERE physical_identifier" ~ among -%}
  {%- if adapter.get_relation(database=dbt_virtual.active_database(), schema=phys_schema, identifier='_releases') is not none -%}
    {%- set sql = sql ~ " UNION ALL SELECT physical_identifier, target_environment FROM "
      ~ dbt_virtual.registry_relation(phys_schema, '_releases')
      ~ " WHERE status IN ('promoted', 'rolled_back') AND physical_identifier" ~ among -%}
  {%- endif -%}
  {%- set users = {} -%}
  {%- set rows = run_query(sql) -%}
  {%- for row in (rows.rows if rows else []) -%}
    {%- do users.setdefault(row[0], []).append(row[1]) -%}
  {%- endfor -%}
  {%- set found = {} -%}
  {%- for identifier, envs in users.items() -%}
    {%- for writer in writers if writer in envs and identifier not in found -%}
      {%- do found.update({identifier: writer}) -%}
    {%- endfor -%}
  {%- endfor -%}
  {{ return(found) }}
{%- endmacro %}


{% macro prepare_intervals() -%}
  {#- on-run-start, after seeding: removes the days this run is about to write and notes them as `pending`.
      Safe to run twice (the CLI's build runs both hooks). -#}
  {%- if not execute or (flags.WHICH is defined and flags.WHICH not in ['run', 'build', 'retry'])
        or dbt_virtual.interval_var_names() is none -%}
    {{ return('') }}
  {%- endif -%}
  {%- if flags.WHICH == 'retry' and selected_resources is defined and (selected_resources | length) == 0
        and var('_dbt_virtual_retry', none) is none -%}
    {%- for node in graph.nodes.values() if dbt_virtual.records_days(node) -%}
      {{ exceptions.raise_compiler_error(
        "dbt-virtual: a plain `dbt retry` does not say which `interval` models it runs, so their days cannot be "
        ~ "recorded. Run the build again instead, e.g. `dbt-virtual build`.") }}
    {%- endfor -%}
  {%- endif -%}
  {%- set by_schema = {} -%}
  {%- for node in dbt_virtual.selected_virtual_incrementals() if dbt_virtual.records_days(node) -%}
    {%- set phys_schema = dbt_virtual.physical_schema_for_node(node) -%}
    {%- if phys_schema not in by_schema -%}
      {%- do dbt_virtual.ensure_registry(dbt_virtual.node_location(node)) -%}
      {%- do by_schema.update({phys_schema: []}) -%}
    {%- endif -%}
    {%- do by_schema[phys_schema].append(node) -%}
  {%- endfor -%}
  {%- if not by_schema -%}
    {{ return('') }}
  {%- endif -%}
  {%- set window = dbt_virtual.interval_window() -%}
  {%- set today = run_started_at.strftime('%Y-%m-%d') -%}
  {#- The window vars usually are `partial_build_vars` too. They say which days are written, and those are recorded;
      any other reason (`--empty`, a sample var) leaves the days it writes incomplete. -#}
  {%- set window_vars = dbt_virtual.interval_var_names().values() | list -%}
  {%- set records_nothing = (dbt_virtual.build_partial_reasons(ignore=window_vars) | length) > 0 -%}

  {%- set env_name = dbt_virtual.get_current_env() -%}
  {%- set writes = [] -%}
  {%- set unknown = [] -%}
  {%- set refused = [] -%}
  {%- for phys_schema, nodes in by_schema.items() -%}
    {%- set identifiers = [] -%}
    {%- for node in nodes -%}
      {%- do identifiers.append(dbt_virtual.interval_table_of(node)[1]) -%}
    {%- endfor -%}
    {%- set existing_rows = dbt_virtual.interval_rows(phys_schema, identifiers) -%}
    {#- DECISION(one_writer_per_interval_table): checked before any table is written. -#}
    {%- set owners = dbt_virtual.table_writers(phys_schema, identifiers) -%}
    {%- set values = [] -%}
    {%- set rewritten = [] -%}
    {%- for node in nodes -%}
      {%- set table = dbt_virtual.interval_table_of(node) -%}
      {%- set relation = table[0] -%}
      {%- set identifier = table[1] -%}
      {%- set name = dbt_virtual.node_attr(node, 'name', '') -%}
      {%- set fp = dbt_virtual.node_fingerprint_of_alias(node) -%}
      {%- set declared_start = dbt_virtual.parse_day(dbt_virtual.interval_declaration(node)['start'], false) -%}
      {%- set rows = existing_rows.get(identifier, []) -%}
      {%- set exists = adapter.get_relation(database=relation.database, schema=relation.schema, identifier=relation.identifier) is not none -%}
      {%- set replaces = not exists or not dbt_virtual.appends_to_table(node) -%}
      {%- set tracked = rows | selectattr('origin', 'equalto', 'tracked') | list | length > 0 -%}
      {%- set owner = owners.get(identifier) -%}
      {%- if exists and (replaces or tracked) and owner is not none -%}
        {%- if replaces and window is not none -%}
          {%- do refused.append(name ~ ": a `--full-refresh` over a window would leave the table that '" ~ owner
            ~ "' uses with only those days. Rebuild it without a window, or leave the model out") -%}
        {%- elif owner != env_name -%}
          {%- do refused.append(name ~ ": only '" ~ owner ~ "' writes the table it uses, and this run is in '" ~ env_name
            ~ "'. Leave the model out with `--exclude " ~ name ~ "`") -%}
        {%- endif -%}
      {%- endif -%}
      {%- if replaces or tracked -%}
        {%- set write_start = declared_start -%}
        {%- set write_end = today -%}
        {%- if window is not none -%}
          {%- set write_start = [window[0], declared_start] | max -%}
          {%- set write_end = [window[1], today] | min -%}
        {%- elif not replaces -%}
          {%- do unknown.append(name) -%}
        {%- endif -%}
        {%- do rewritten.append(identifier) -%}
        {%- do values.append(dbt_virtual.interval_value_sql(name, fp, identifier, {'origin': 'tracked'})) -%}
        {%- if not replaces -%}
          {#- What stays: every day the run does not write. -#}
          {%- for row in rows if row['origin'] in ['built', 'inherited'] -%}
            {#- The run writes today's partial day and later too, so those are removed up to the window's end. -#}
            {%- for rest in dbt_virtual.subtract_days([row['start'], row['end']],
                  window[0] if window is not none else '0001-01-01', window[1] if window is not none else '9999-12-31') -%}
              {%- do values.append(dbt_virtual.interval_value_sql(name, fp, identifier,
                {'origin': row['origin'], 'start': rest[0], 'end': rest[1], 'recorded_at': row['recorded_at']})) -%}
            {%- endfor -%}
          {%- endfor -%}
        {%- endif -%}
        {%- if not records_nothing and write_start < write_end -%}
          {%- do values.append(dbt_virtual.interval_value_sql(name, fp, identifier,
            {'origin': 'pending', 'start': write_start, 'end': write_end, 'run_id': invocation_id})) -%}
        {%- endif -%}
      {%- endif -%}
    {%- endfor -%}
    {%- if rewritten -%}
      {%- do writes.append([phys_schema, dbt_virtual.identifiers_sql(rewritten) ~ " AND origin IS NOT NULL", values]) -%}
    {%- endif -%}
  {%- endfor -%}
  {%- if refused -%}
    {%- do dbt_virtual.release_leases_in(by_schema.keys() | list) -%}
    {{ exceptions.raise_compiler_error(
      "dbt-virtual: nothing was written. " ~ (refused | sort | join('. ')) ~ ".") }}
  {%- endif -%}
  {%- if unknown -%}
    {%- do dbt_virtual.release_leases_in(by_schema.keys() | list) -%}
    {{ exceptions.raise_compiler_error(
      "dbt-virtual: the days of " ~ (unknown | sort | join(', ')) ~ " are recorded and no window is set, so nothing "
      ~ "says which days this run writes. Set the `interval_vars` (a default in dbt_project.yml counts), or "
      ~ "rebuild with `--full-refresh`.") }}
  {%- endif -%}
  {%- for write in writes -%}
    {%- do dbt_virtual.write_interval_rows(write[0], write[1], write[2]) -%}
  {%- endfor -%}
{%- endmacro %}


{% macro record_intervals(results) -%}
  {#- on-run-end, after the registry rows: turns the `pending` days of each model that succeeded into `built`
      ones, as far as what it read was complete. -#}
  {%- if dbt_virtual.interval_var_names() is none -%}
    {{ return('') }}
  {%- endif -%}
  {%- set env_name = dbt_virtual.get_current_env() -%}
  {%- set ran = {} -%}
  {%- for r in results if dbt_virtual.records_days(r.node) -%}
    {%- do ran.update({dbt_virtual.node_attr(r.node, 'name', ''): (r.status | string | lower).split('.')[-1] == 'success'}) -%}
  {%- endfor -%}
  {%- if not ran -%}
    {{ return('') }}
  {%- endif -%}
  {#- Parents first, so a child sees what this run recorded for them. -#}
  {%- set todo = [] -%}
  {%- for r in results if dbt_virtual.node_attr(r.node, 'name', '') in ran and dbt_virtual.records_days(r.node) -%}
    {%- do todo.append(r.node) -%}
  {%- endfor -%}
  {%- set done = [] -%}
  {%- for _ in range(todo | length) -%}
    {%- for node in todo if dbt_virtual.node_attr(node, 'name', '') not in done -%}
      {%- set waiting = false -%}
      {%- set blocked = namespace(yes=false) -%}
      {%- for parent in dbt_virtual.virtual_ancestors(node)['virtual'] -%}
        {%- set parent_name = dbt_virtual.node_attr(parent, 'name', '') -%}
        {%- if parent_name in ran and parent_name not in done -%}
          {%- set blocked.yes = true -%}
        {%- endif -%}
      {%- endfor -%}
      {%- if not blocked.yes -%}
        {%- do dbt_virtual.record_model_days(node, env_name, ran[dbt_virtual.node_attr(node, 'name', '')]) -%}
        {%- do done.append(dbt_virtual.node_attr(node, 'name', '')) -%}
      {%- endif -%}
    {%- endfor -%}
  {%- endfor -%}
{%- endmacro %}


{% macro record_model_days(node, env_name, succeeded) -%}
  {%- set phys_schema = dbt_virtual.physical_schema_for_node(node) -%}
  {%- set table = dbt_virtual.interval_table_of(node) -%}
  {%- set identifier = table[1] -%}
  {%- set name = dbt_virtual.node_attr(node, 'name', '') -%}
  {%- set rows = dbt_virtual.interval_rows(phys_schema, [identifier]).get(identifier, []) -%}
  {%- set pending = rows | selectattr('origin', 'equalto', 'pending') | selectattr('run_id', 'equalto', invocation_id) | list -%}
  {%- if not pending -%}
    {{ return('') }}
  {%- endif -%}

  {%- set record = succeeded -%}
  {%- if record and dbt_virtual.build_lease_minutes() > 0 -%}
    {#- A run that lost its lease cannot know what the table holds now. -#}
    {%- set lease = run_query("SELECT owner FROM " ~ dbt_virtual.registry_relation(phys_schema, '_locks')
      ~ " WHERE environment = " ~ dbt_virtual.sql_string_literal('table:' ~ table[0].identifier)) -%}
    {%- set record = lease.rows | length == 1 and lease.rows[0][0] == dbt_virtual.run_lease_owner(env_name) -%}
  {%- endif -%}

  {%- set days = [] -%}
  {%- if record -%}
    {%- set days = [[pending[0]['start'], pending[0]['end']]] -%}
    {%- set lookback = dbt_virtual.interval_declaration(node).get('lookback', 0) | int -%}
    {%- set ancestors = dbt_virtual.virtual_ancestors(node)['virtual'] -%}
    {%- if ancestors -%}
      {%- set names = [] -%}
      {%- for parent in ancestors -%}
        {%- do names.append(dbt_virtual.sql_string_literal(dbt_virtual.node_attr(parent, 'name', ''))) -%}
      {%- endfor -%}
      {%- set parent_schema = dbt_virtual.physical_schema_for_node(ancestors[0]) -%}
      {%- set pointer_rows = run_query("SELECT model_name, physical_identifier, build_quality FROM "
        ~ dbt_virtual.registry_relation(parent_schema, '_environments')
        ~ " WHERE environment = " ~ dbt_virtual.sql_string_literal(env_name) ~ " AND model_name IN (" ~ (names | join(', ')) ~ ")") -%}
      {%- set pointers = {} -%}
      {%- for r in (pointer_rows.rows if pointer_rows else []) -%}
        {%- do pointers.update({r[0]: [r[1], r[2]]}) -%}
      {%- endfor -%}
      {%- set left = namespace(days=days) -%}
      {%- for parent in ancestors -%}
        {%- set pointer = pointers.get(dbt_virtual.node_attr(parent, 'name', '')) -%}
        {%- set parent_rows = dbt_virtual.interval_rows(parent_schema, [pointer[0]]).get(pointer[0], [])
          if pointer is not none and dbt_virtual.records_days(parent) else [] -%}
        {%- if parent_rows | selectattr('origin', 'equalto', 'tracked') | list -%}
          {%- set held = [] -%}
          {%- for row in parent_rows if row['origin'] in ['built', 'inherited'] -%}
            {%- do held.append([row['start'], row['end']]) -%}
          {%- endfor -%}
          {%- set parent_start = dbt_virtual.parse_day(dbt_virtual.interval_declaration(parent)['start'], false) -%}
          {%- set left.days = dbt_virtual.intersect_days(left.days, dbt_virtual.days_a_child_can_use(held, parent_start, lookback)) -%}
        {%- elif pointer is none or pointer[1] == 'partial' -%}
          {%- set left.days = [] -%}
        {%- endif -%}
      {%- endfor -%}
      {%- set days = left.days -%}
    {%- endif -%}
  {%- endif -%}

  {%- set values = [] -%}
  {%- set created_at = dbt_virtual.table_created_at(table[0]) if days else none -%}
  {%- for day in days -%}
    {%- do values.append(dbt_virtual.interval_value_sql(name, pending[0]['fingerprint'], identifier,
      {'origin': 'built', 'start': day[0], 'end': day[1], 'created_at': created_at})) -%}
  {%- endfor -%}
  {%- do dbt_virtual.write_interval_rows(phys_schema,
    dbt_virtual.identifiers_sql([identifier]) ~ " AND origin = 'pending' AND run_id = " ~ dbt_virtual.sql_string_literal(invocation_id),
    values) -%}
{%- endmacro %}


{% macro inherit_intervals(node, source_identifier, source_schema, source_database, base_env) -%}
  {#- The days of a clone: those recorded for the source, or, for a source that was never tracked (it is not
      `partial`, or it would not be cloned), every day from `start` that had ended when `base_env` last
      registered it or the warehouse last wrote it. -#}
  {%- if not dbt_virtual.records_days(node) -%}
    {{ return('') }}
  {%- endif -%}
  {%- set phys_schema = dbt_virtual.physical_schema_for_node(node) -%}
  {%- set table = dbt_virtual.interval_table_of(node) -%}
  {%- set name = dbt_virtual.node_attr(node, 'name', '') -%}
  {%- set fp = dbt_virtual.node_fingerprint_of_alias(node) -%}
  {%- set source = source_schema ~ '.' ~ source_identifier.identifier -%}
  {%- set registry_db = source_database -%}
  {%- set rows = [] -%}
  {%- set columns = [] -%}
  {%- set registry_rel = adapter.get_relation(database=registry_db or dbt_virtual.active_database(), schema=source_schema, identifier='_intervals') -%}
  {%- if registry_rel is not none -%}
    {%- set columns = adapter.get_columns_in_relation(registry_rel) | map(attribute='name') | map('lower') | list -%}
  {%- endif -%}
  {%- if 'origin' in columns -%}
    {%- set rows = dbt_virtual.interval_rows(source_schema, [source], registry_db).get(source, []) -%}
  {%- endif -%}
  {%- set created_at = dbt_virtual.table_created_at(table[0]) -%}
  {%- set values = [dbt_virtual.interval_value_sql(name, fp, table[1], {'origin': 'tracked'})] -%}
  {%- if rows | selectattr('origin', 'equalto', 'tracked') | list -%}
    {%- for row in rows if row['origin'] in ['built', 'inherited'] -%}
      {%- do values.append(dbt_virtual.interval_value_sql(name, fp, table[1], {'origin': 'inherited',
        'start': row['start'], 'end': row['end'], 'recorded_at': row['recorded_at'], 'created_at': created_at})) -%}
    {%- endfor -%}
  {%- else -%}
    {%- set start = dbt_virtual.parse_day(dbt_virtual.interval_declaration(node)['start'], false) -%}
    {%- set query = dbt_virtual.table_modified_at_sql(source_identifier) -%}
    {%- if not query -%}
      {%- set query = "SELECT MAX(updated_at) FROM " ~ dbt_virtual.registry_relation(source_schema, '_environments', registry_db)
        ~ " WHERE environment = " ~ dbt_virtual.sql_string_literal(base_env) ~ " AND physical_identifier = " ~ dbt_virtual.sql_string_literal(source) -%}
    {%- endif -%}
    {%- set modified = run_query(query) -%}
    {%- if modified and modified.rows and modified.rows[0][0] is not none -%}
      {%- set last = (modified.rows[0][0] | string)[:10] -%}
      {%- if start < last -%}
        {%- do values.append(dbt_virtual.interval_value_sql(name, fp, table[1],
          {'origin': 'inherited', 'start': start, 'end': last, 'recorded_at': modified.rows[0][0] | string, 'created_at': created_at})) -%}
      {%- endif -%}
    {%- endif -%}
  {%- endif -%}
  {%- do dbt_virtual.write_interval_rows(phys_schema, dbt_virtual.identifiers_sql([table[1]]) ~ " AND origin IS NOT NULL", values) -%}
{%- endmacro %}


{% macro table_created_at(relation) -%}
  {#- When the table was created, as text; none where the warehouse does not say (DuckDB, PostgreSQL). A later
      reader ignores the days of a table that was replaced by someone who does not record them. -#}
  {%- set query = dbt_virtual.table_created_at_sql(relation) -%}
  {%- if not query -%}
    {{ return(none) }}
  {%- endif -%}
  {%- set rows = run_query(query) -%}
  {{ return(rows.rows[0][0] | string if rows and rows.rows else none) }}
{%- endmacro %}


{% macro table_created_at_sql(relation) -%}
  {{ return(adapter.dispatch('table_created_at_sql', 'dbt_virtual')(relation)) }}
{%- endmacro %}

{% macro bigquery__table_created_at_sql(relation) -%}
  {{ return("SELECT creation_time FROM `" ~ relation.database ~ "`.`" ~ relation.schema ~ "`.__TABLES__ WHERE table_id = '" ~ relation.identifier ~ "'") }}
{%- endmacro %}

{% macro snowflake__table_created_at_sql(relation) -%}
  {{ return("SELECT created FROM " ~ relation.database ~ ".INFORMATION_SCHEMA.TABLES WHERE table_schema = UPPER('" ~ relation.schema ~ "') AND table_name = UPPER('" ~ relation.identifier ~ "')") }}
{%- endmacro %}

{% macro default__table_created_at_sql(relation) -%}
  {{ return('') }}
{%- endmacro %}


{% macro table_modified_at_sql(relation) -%}
  {{ return(adapter.dispatch('table_modified_at_sql', 'dbt_virtual')(relation)) }}
{%- endmacro %}

{% macro bigquery__table_modified_at_sql(relation) -%}
  {{ return("SELECT TIMESTAMP_MILLIS(last_modified_time) FROM `" ~ relation.database ~ "`.`" ~ relation.schema ~ "`.__TABLES__ WHERE table_id = '" ~ relation.identifier ~ "'") }}
{%- endmacro %}

{% macro snowflake__table_modified_at_sql(relation) -%}
  {{ return("SELECT last_altered FROM " ~ relation.database ~ ".INFORMATION_SCHEMA.TABLES WHERE table_schema = UPPER('" ~ relation.schema ~ "') AND table_name = UPPER('" ~ relation.identifier ~ "')") }}
{%- endmacro %}

{% macro default__table_modified_at_sql(relation) -%}
  {{ return('') }}
{%- endmacro %}


{% macro add_days(day, count) -%}
  {{ return((modules.datetime.date.fromisoformat(day) + modules.datetime.timedelta(days=count)).isoformat()) }}
{%- endmacro %}


{% macro subtract_all(ranges, start, end) -%}
  {%- set rest = [] -%}
  {%- for r in ranges -%}
    {%- do rest.extend(dbt_virtual.subtract_days(r, start, end)) -%}
  {%- endfor -%}
  {{ return(rest) }}
{%- endmacro %}


{% macro days_that_count(rows, parent_rows, lookback, today, created_at=none) -%}
  {#- The days of a table that still count (spec, section 2). `rows` are its rows of `_intervals`,
      `parent_rows` the `built` rows of its `interval` parents.
      - A row of a table that was created again since is ignored.
      - A day stops counting when a parent builds it, or a day it looks back to, after it was built.
      - A day that left the lookback counts only if it was built at least `lookback` days after it. -#}
  {%- set counted = [] -%}
  {%- set recent = dbt_virtual.add_days(today, -lookback) -%}
  {%- for row in rows if row['origin'] in ['built', 'inherited']
        and not (created_at and row['created_at'] and row['created_at'] != created_at) -%}
    {%- set held = namespace(ranges=[[row['start'], row['end']]]) -%}
    {%- for parent in parent_rows if parent['recorded_at'] > row['recorded_at'] -%}
      {%- set held.ranges = dbt_virtual.subtract_all(held.ranges, parent['start'], dbt_virtual.add_days(parent['end'], lookback)) -%}
    {%- endfor -%}
    {%- set settled = dbt_virtual.add_days(row['recorded_at'][:10], 1 - lookback) -%}
    {%- for r in held.ranges -%}
      {%- if r[0] < ([r[1], settled] | min) -%}{%- do counted.append([r[0], [r[1], settled] | min]) -%}{%- endif -%}
      {%- if ([r[0], recent] | max) < r[1] -%}{%- do counted.append([[r[0], recent] | max, r[1]]) -%}{%- endif -%}
    {%- endfor -%}
  {%- endfor -%}
  {{ return(dbt_virtual.merge_days(counted)) }}
{%- endmacro %}


{% macro missing_days(start, today, counted) -%}
  {%- set missing = namespace(ranges=[[start, today]] if start < today else []) -%}
  {%- for r in counted -%}
    {%- set missing.ranges = dbt_virtual.subtract_all(missing.ranges, r[0], r[1]) -%}
  {%- endfor -%}
  {{ return(missing.ranges) }}
{%- endmacro %}


{% macro describe_days(ranges) -%}
  {%- set parts = [] -%}
  {%- set total = namespace(days=0) -%}
  {%- for r in ranges -%}
    {%- set count = (modules.datetime.date.fromisoformat(r[1]) - modules.datetime.date.fromisoformat(r[0])).days -%}
    {%- set total.days = total.days + count -%}
    {%- do parts.append(r[0] if count == 1 else r[0] ~ '..' ~ dbt_virtual.add_days(r[1], -1)) -%}
  {%- endfor -%}
  {{ return((parts | join(', ')) ~ ' (' ~ total.days ~ ' day(s))') }}
{%- endmacro %}


{% macro promotion_days(rows, to_env, phys_schema, source_schema, source_database=none, command='promote') -%}
  {#- For the release `rows` (`model_name, resource_type, fingerprint, physical_identifier, ...`): which tables
      are tracked, so promotion judges them by their days and not by `build_quality`, and which of those, about to
      become `to_env`'s table, miss days. One that `to_env` already uses is only reported. -#}
  {%- set result = {'tracked': [], 'problems': [], 'missing': []} -%}
  {%- if dbt_virtual.interval_var_names() is none -%}
    {{ return(result) }}
  {%- endif -%}
  {%- set identifiers = {} -%}
  {%- for row in rows if row[1] == 'model' -%}
    {%- do identifiers.update({row[0]: row[3]}) -%}
  {%- endfor -%}
  {%- set interval_nodes = [] -%}
  {%- for node in graph.nodes.values() if dbt_virtual.records_days(node) and dbt_virtual.node_attr(node, 'name', '') in identifiers -%}
    {%- do interval_nodes.append(node) -%}
  {%- endfor -%}
  {%- set registry_rel = adapter.get_relation(database=source_database or dbt_virtual.active_database(), schema=source_schema, identifier='_intervals') -%}
  {%- if not interval_nodes or registry_rel is none
        or 'origin' not in (adapter.get_columns_in_relation(registry_rel) | map(attribute='name') | map('lower') | list) -%}
    {{ return(result) }}
  {%- endif -%}
  {%- set recorded = dbt_virtual.interval_rows(source_schema, identifiers.values() | list, source_database) -%}
  {%- set target_rows = run_query("SELECT model_name, physical_identifier FROM "
    ~ dbt_virtual.registry_relation(phys_schema, '_environments') ~ " WHERE environment = " ~ dbt_virtual.sql_string_literal(to_env)) -%}
  {%- set in_target = {} -%}
  {%- for r in (target_rows.rows if target_rows else []) -%}
    {%- do in_target.update({r[0]: r[1].split('.')[-1]}) -%}
  {%- endfor -%}
  {%- set today = run_started_at.strftime('%Y-%m-%d') -%}

  {%- for node in interval_nodes -%}
    {%- set name = dbt_virtual.node_attr(node, 'name', '') -%}
    {%- set identifier = identifiers[name] -%}
    {%- set own = recorded.get(identifier, []) -%}
    {%- if own | selectattr('origin', 'equalto', 'tracked') | list -%}
      {%- do result['tracked'].append(name) -%}
      {%- set declared = dbt_virtual.interval_declaration(node) -%}
      {%- set parent_rows = [] -%}
      {%- for parent in dbt_virtual.virtual_ancestors(node)['virtual'] if dbt_virtual.records_days(parent) -%}
        {%- for row in recorded.get(identifiers.get(dbt_virtual.node_attr(parent, 'name', '')), []) if row['origin'] == 'built' -%}
          {%- do parent_rows.append(row) -%}
        {%- endfor -%}
      {%- endfor -%}
      {%- set table = api.Relation.create(database=source_database or dbt_virtual.active_database(), schema=source_schema,
        identifier=identifier.split('.')[-1], type='table') -%}
      {%- set counted = dbt_virtual.days_that_count(own, parent_rows, declared.get('lookback', 0) | int, today,
        dbt_virtual.table_created_at(table)) -%}
      {%- set missing = dbt_virtual.missing_days(dbt_virtual.parse_day(declared['start'], false), today, counted) -%}
      {%- if missing -%}
        {%- set text = name ~ ' misses ' ~ dbt_virtual.describe_days(missing) -%}
        {%- if in_target.get(name) == identifier.split('.')[-1] -%}
          {{ log("dbt-virtual " ~ command ~ " [" ~ to_env ~ "] WARNING: " ~ text ~ "; " ~ to_env ~ " already uses this table.", info=True) }}
        {%- else -%}
          {%- do result['problems'].append(text) -%}
          {%- do result['missing'].append({'model': name, 'ranges': missing}) -%}
        {%- endif -%}
      {%- endif -%}
    {%- endif -%}
  {%- endfor -%}
  {{ return(result) }}
{%- endmacro %}


{% macro virtual_missing_days(from_env, to_env, release_id='', location=none) -%}
  {#- run-operation for `promote --fill` and `plan`: what `promote` would refuse as incomplete, as one
      `DBT_VIRTUAL_MISSING_JSON:` line: the days that tracked tables miss and the partial `table` models, with the
      fingerprints of the release. Without `release_id`: the tables `from_env` points at. Changes nothing. -#}
  {%- set phys_schema = dbt_virtual.physical_schema_for(location) -%}
  {%- set source = dbt_virtual.registry_relation(phys_schema, '_releases' if release_id else '_environments') -%}
  {%- set where = ("release_id = " ~ dbt_virtual.sql_string_literal(release_id) ~ " AND source_environment = " if release_id else "environment = ")
    ~ dbt_virtual.sql_string_literal(from_env) -%}
  {%- set rows = [] -%}
  {%- if release_id or adapter.get_relation(database=dbt_virtual.active_database(), schema=phys_schema, identifier='_environments') is not none -%}
    {%- set found = run_query("SELECT model_name, resource_type, fingerprint, physical_identifier, build_quality FROM "
      ~ source ~ " WHERE " ~ where) -%}
    {%- set rows = found.rows if found else [] -%}
  {%- endif -%}
  {%- if release_id and not rows -%}
    {{ exceptions.raise_compiler_error("dbt-virtual: release '" ~ release_id ~ "' of environment '" ~ from_env ~ "' is not registered.") }}
  {%- endif -%}
  {%- set fingerprints = {} -%}
  {%- set partial = [] -%}
  {#- The quality `promote` judges: the latest registration of the table, else the row's own. -#}
  {%- set table_quality = dbt_virtual.physical_table_quality(phys_schema) if rows else {} -%}
  {%- for row in rows -%}
    {%- do fingerprints.update({row[0]: row[2]}) -%}
    {%- set quality = dbt_virtual.latest_quality(table_quality, row[1], row[3], row[4]) -%}
    {%- set node = dbt_virtual.virtual_node_by_name(row[0]) if row[1] == 'model' and quality == 'partial' else none -%}
    {%- if node is not none and dbt_virtual.node_attr(dbt_virtual.node_attr(node, 'config', {}), 'materialized', '') == 'table' -%}
      {%- do partial.append(row[0]) -%}
    {%- endif -%}
  {%- endfor -%}
  {%- set days = dbt_virtual.promotion_days(rows, to_env, phys_schema, phys_schema, command='plan') -%}
  {{ log("DBT_VIRTUAL_MISSING_JSON:" ~ tojson({'fingerprints': fingerprints, 'missing': days['missing'], 'partial': partial | sort}), info=True) }}
{%- endmacro %}


{% macro virtual_mark_rebuilt(from_env, release_id, models, location=none) -%}
  {#- `promote --fill`: the release's row of a `table` model that was just rebuilt whole says `partial` still.
      Only for a table that `from_env` now holds as `full` under the same physical name. -#}
  {%- set phys_schema = dbt_virtual.physical_schema_for(location) -%}
  {%- set names = [] -%}
  {%- for name in models -%}
    {%- do names.append(dbt_virtual.sql_string_literal(name)) -%}
  {%- endfor -%}
  {%- do dbt_virtual.exec_ddl_dml("UPDATE " ~ dbt_virtual.registry_relation(phys_schema, '_releases') ~ " SET build_quality = 'full'"
    ~ " WHERE release_id = " ~ dbt_virtual.sql_string_literal(release_id) ~ " AND model_name IN (" ~ (names | join(', ')) ~ ")"
    ~ " AND physical_identifier IN (SELECT e.physical_identifier FROM " ~ dbt_virtual.registry_relation(phys_schema, '_environments')
    ~ " AS e WHERE e.environment = " ~ dbt_virtual.sql_string_literal(from_env) ~ " AND e.build_quality = 'full')") -%}
{%- endmacro %}


{% macro copy_intervals(phys_schema, source_identifier, target_identifier, source_schema, source_database) -%}
  {#- A promotion into another location clones the table; its days go with it. -#}
  {%- set rows = dbt_virtual.interval_rows(source_schema, [source_identifier], source_database).get(source_identifier, []) -%}
  {%- if rows | selectattr('origin', 'equalto', 'tracked') | list -%}
    {%- set table = api.Relation.create(database=dbt_virtual.active_database(), schema=phys_schema,
      identifier=target_identifier.split('.')[-1], type='table') -%}
    {%- set created_at = dbt_virtual.table_created_at(table) -%}
    {%- set values = [] -%}
    {%- for row in rows if row['origin'] != 'pending' -%}
      {%- do values.append(dbt_virtual.interval_value_sql(row['model'], row['fingerprint'], target_identifier,
        {'origin': row['origin'], 'start': row['start'], 'end': row['end'], 'recorded_at': row['recorded_at'], 'created_at': created_at})) -%}
    {%- endfor -%}
    {%- do dbt_virtual.write_interval_rows(phys_schema, dbt_virtual.identifiers_sql([target_identifier]) ~ " AND origin IS NOT NULL", values) -%}
  {%- endif -%}
{%- endmacro %}
