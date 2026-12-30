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
  missing, never days too many. On BigQuery a DELETE and the INSERT after it are separate jobs: rows that stay are
  therefore never deleted and written again, the `tracked` marker above all.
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
  {%- set package = meta.get('dbt_virtual') -%}
  {{ return(package.get('interval') if package is mapping else none) }}
{%- endmacro %}


{% macro interval_start(node) -%}
  {{ return(dbt_virtual.parse_day(dbt_virtual.interval_declaration(node)['start'], false)) }}
{%- endmacro %}


{% macro virtual_ancestors(node) -%}
  {#- {'virtual': the nearest virtual ancestors, up to and including `interval` ones, 'outside': true when some
      ancestor model or snapshot is not built by dbt-virtual, however far up}. Ephemeral models are SQL of
      their children; seeds and sources are not models. Worked out once per model and run. -#}
  {%- set known = dbt_virtual.this_run().setdefault('ancestors', {}) -%}
  {%- set own_uid = dbt_virtual.node_attr(node, 'unique_id', '') -%}
  {%- if own_uid and own_uid in known -%}
    {{ return(known[own_uid]) }}
  {%- endif -%}
  {%- set found = {} -%}
  {%- set outside = namespace(any=false) -%}
  {#- A model can be reached both directly and through an `interval` one, in any order: it is walked once each way. -#}
  {%- set seen = {} -%}
  {%- set todo = [] -%}
  {%- for uid in (dbt_virtual.node_attr(dbt_virtual.node_attr(node, 'depends_on', {}), 'nodes', []) or []) -%}
    {%- do todo.append([uid, true]) -%}
  {%- endfor -%}
  {%- for _ in range(100000) if todo -%}
    {%- set uid, direct = todo.pop() -%}
    {%- set parent = graph.nodes.get(uid) -%}
    {%- if parent is not none and (uid, direct) not in seen -%}
      {%- do seen.update({(uid, direct): true}) -%}
      {%- set kind = dbt_virtual.node_attr(parent, 'resource_type', '') | string -%}
      {%- set ephemeral = dbt_virtual.node_attr(dbt_virtual.node_attr(parent, 'config', {}), 'materialized', '') == 'ephemeral' -%}
      {%- if kind == 'snapshot' or (kind == 'model' and not ephemeral and not dbt_virtual.is_virtual_node(parent)) -%}
        {%- set outside.any = true -%}
      {%- elif kind == 'model' -%}
        {%- set up_direct = direct -%}
        {%- if not ephemeral and direct -%}
          {%- do found.update({uid: parent}) -%}
          {%- set up_direct = dbt_virtual.interval_declaration(parent) is none -%}
        {%- endif -%}
        {%- for up in (dbt_virtual.node_attr(dbt_virtual.node_attr(parent, 'depends_on', {}), 'nodes', []) or []) -%}
          {%- do todo.append([up, up_direct]) -%}
        {%- endfor -%}
      {%- endif -%}
    {%- endif -%}
  {%- endfor -%}
  {%- set result = {'virtual': found.values() | list, 'outside': outside.any} -%}
  {%- if own_uid -%}
    {%- do known.update({own_uid: result}) -%}
  {%- endif -%}
  {{ return(result) }}
{%- endmacro %}


{% macro records_days(node) -%}
  {#- Below a model that dbt-virtual does not build, nothing knows what that model held. The checks of the node itself
      come first: this runs for every node of the project. -#}
  {%- if dbt_virtual.node_attr(dbt_virtual.node_attr(node, 'config', {}), 'materialized', '') != 'incremental'
        or dbt_virtual.interval_declaration(node) is none
        or dbt_virtual.interval_var_names() is none
        or not dbt_virtual.is_virtual_node(node) -%}
    {{ return(false) }}
  {%- endif -%}
  {{ return(not dbt_virtual.virtual_ancestors(node)['outside']) }}
{%- endmacro %}


{% macro parse_day(value, round_up) -%}
  {#- The UTC day of a date, with or without a time and an offset, as `YYYY-MM-DD`. `round_up`: the next day when it
      has a time of day. -#}
  {%- set text = value | string | trim -%}
  {%- if text | length == 8 and text.isdigit() -%}
    {%- set text = text[:4] ~ '-' ~ text[4:6] ~ '-' ~ text[6:] -%}
  {%- endif -%}
  {%- set m = modules.re.match(
    '^([0-9]{4})-([0-9]{2})-([0-9]{2})([T ]([0-9]{2}):([0-9]{2})(:([0-9]{2})([.]([0-9]+))?)?)? ?(Z|UTC|([+-])([0-9]{2}):?([0-9]{2})?)?$', text) -%}
  {%- if not m -%}
    {{ exceptions.raise_compiler_error("dbt-virtual: '" ~ value ~ "' is not a date (`YYYY-MM-DD`, with or without a time) that a window or an `interval` start can use.") }}
  {%- endif -%}
  {%- set at = modules.datetime.datetime(m.group(1) | int, m.group(2) | int, m.group(3) | int,
    (m.group(5) or 0) | int, (m.group(6) or 0) | int, (m.group(8) or 0) | int) -%}
  {%- if m.group(12) -%}
    {%- set offset = modules.datetime.timedelta(hours=m.group(13) | int, minutes=(m.group(14) or 0) | int) -%}
    {%- set at = at - offset if m.group(12) == '+' else at + offset -%}
  {%- endif -%}
  {%- set day = at.date() -%}
  {%- if round_up and (at.hour or at.minute or at.second or (m.group(10) or '0') | int) -%}
    {%- set day = day + modules.datetime.timedelta(days=1) -%}
  {%- endif -%}
  {{ return(day.isoformat()) }}
{%- endmacro %}


{% macro interval_window() -%}
  {#- None when neither window var is set, else two ranges [start, end) of days: `whole`, the days that the window
      covers from midnight to midnight, and `touched`, those of which it covers any part. A day that is only touched
      is rewritten in part, so it is removed and not recorded. -#}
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
  {{ return({
    'whole': [dbt_virtual.parse_day(start, true), dbt_virtual.parse_day(end, false)],
    'touched': [dbt_virtual.parse_day(start, false), dbt_virtual.parse_day(end, true)]
  }) }}
{%- endmacro %}


{% macro interval_run() -%}
  {#- What this run writes: its window, and whether it writes the whole of those days. The window vars usually are
      `partial_build_vars` too, or dates in `--vars`: they say which days are written. Any other reason (`--empty`,
      `--sample`, a second date var) leaves the days incomplete. -#}
  {%- set window_vars = dbt_virtual.interval_var_names().values() | list -%}
  {%- set other = dbt_virtual.build_partial_reasons(ignore=window_vars) + (dbt_virtual.date_window_vars() | reject('in', window_vars) | list) -%}
  {{ return({'window': dbt_virtual.interval_window(), 'whole_days': other | length == 0}) }}
{%- endmacro %}


{% macro check_interval_window(node) -%}
  {#- Model pre-hook (`check_run_lease`): dbt gives a var set under one project's name in `vars:` to that project's
      models and hooks only. The package's on-run-start hook would then take a run over three days for a full one.
      `record_intervals` records only the models noted here. -#}
  {%- set noted = dbt_virtual.this_run().get('interval_run') -%}
  {%- if noted is not none and dbt_virtual.records_days(node) -%}
    {%- if dbt_virtual.interval_run() != noted -%}
      {%- set names = dbt_virtual.interval_var_names() -%}
      {{ exceptions.raise_compiler_error(
        "dbt-virtual: " ~ dbt_virtual.node_attr(node, 'name', '') ~ " sees other values of '" ~ names['start'] ~ "', '" ~ names['end']
        ~ "' or `partial_build_vars` than the on-run-start hook did, so its days cannot be recorded. It was not written. Set these vars "
        ~ "at the top level of `vars:` in dbt_project.yml or in `--vars`, not under a project's name.") }}
    {%- endif -%}
    {%- do dbt_virtual.this_run().setdefault('interval_models', []).append(dbt_virtual.node_attr(node, 'unique_id', '')) -%}
  {%- endif -%}
{%- endmacro %}


{% macro subtract_days(range, start, end) -%}
  {#- `range` [a, b) without [start, end): a list of 0 to 2 ranges. Days are ISO strings, which sort as days. -#}
  {%- set a = range[0] -%}
  {%- set b = range[1] -%}
  {%- if b <= start or a >= end or start >= end -%}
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
  {%- set found = {} -%}
  {%- if tables | length == 0 -%}
    {{ return(found) }}
  {%- endif -%}
  {%- set rows = run_query(
    "SELECT physical_identifier, origin, start_ts, end_ts, CAST(recorded_at AS " ~ ('STRING' if target.type in ['bigquery', 'databricks'] else 'VARCHAR') ~ "), model_name, fingerprint, run_id, table_created_at FROM "
    ~ dbt_virtual.registry_relation(phys_schema, '_intervals', database)
    ~ " WHERE origin IS NOT NULL AND " ~ dbt_virtual.identifiers_sql(tables | unique)
    ~ " ORDER BY physical_identifier, start_ts") -%}
  {%- for r in (rows.rows if rows else []) -%}
    {%- if r[0] not in found -%}
      {%- do found.update({r[0]: []}) -%}
    {%- endif -%}
    {%- do found[r[0]].append({'origin': r[1], 'start': r[2], 'end': r[3], 'recorded_at': r[4], 'model': r[5], 'fingerprint': r[6], 'run_id': r[7], 'created_at': r[8]}) -%}
  {%- endfor -%}
  {{ return(found) }}
{%- endmacro %}


{% macro registry_has_days(phys_schema, database=none) -%}
  {#- False for a registry without `_intervals`, or from before it had an `origin`. -#}
  {%- set relation = adapter.get_relation(database=database or dbt_virtual.active_database(), schema=phys_schema, identifier='_intervals') -%}
  {{ return(relation is not none and 'origin' in (adapter.get_columns_in_relation(relation) | map(attribute='name') | map('lower') | list)) }}
{%- endmacro %}


{% macro is_tracked(rows) -%}
  {{ return(rows | selectattr('origin', 'equalto', 'tracked') | list | length > 0) }}
{%- endmacro %}


{% macro held_days(rows, created_at=none, before=none) -%}
  {#- The `built` and `inherited` rows among `rows` that describe the table as it is: not those of a table that was
      created again since. With `before`, an earlier read of the same rows: only the days that no run wrote in between,
      which are those still under the same `recorded_at`. -#}
  {%- set held = [] -%}
  {%- for row in rows if row['origin'] in ['built', 'inherited']
        and not (created_at and row['created_at'] and row['created_at'] != created_at) -%}
    {%- if before is none -%}
      {%- do held.append(row) -%}
    {%- else -%}
      {%- for old in before if old['origin'] == row['origin'] and old['recorded_at'] == row['recorded_at'] -%}
        {%- set start = [old['start'], row['start']] | max -%}
        {%- set end = [old['end'], row['end']] | min -%}
        {%- if start < end -%}{%- do held.append(dict(row, start=start, end=end)) -%}{%- endif -%}
      {%- endfor -%}
    {%- endif -%}
  {%- endfor -%}
  {{ return(held) }}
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
  {{ return("physical_identifier IN (" ~ dbt_virtual.lease_literals(identifiers) ~ ")") }}
{%- endmacro %}


{% macro forget_days(phys_schema, tables) -%}
  {#- The days recorded for dropped tables go with them. -#}
  {%- if tables and adapter.get_relation(database=dbt_virtual.active_database(), schema=phys_schema, identifier='_intervals') is not none -%}
    {%- set gone = [] -%}
    {%- for table in tables -%}
      {%- do gone.append(phys_schema ~ '.' ~ table) -%}
    {%- endfor -%}
    {%- do dbt_virtual.exec_ddl_dml("DELETE FROM " ~ dbt_virtual.registry_relation(phys_schema, '_intervals') ~ " WHERE " ~ dbt_virtual.identifiers_sql(gone)) -%}
  {%- endif -%}
{%- endmacro %}


{% macro interval_table_of(node) -%}
  {#- (relation, `schema.table` as the registry names it) of the table this run writes for `node`. -#}
  {%- set phys_schema = dbt_virtual.physical_schema_for_node(node) -%}
  {%- set relation = dbt_virtual.incremental_table_relation(node, phys_schema) -%}
  {{ return([relation, phys_schema ~ '.' ~ relation.identifier]) }}
{%- endmacro %}


{% macro node_fingerprint_of_alias(node) -%}
  {%- set name = dbt_virtual.node_attr(node, 'name', '') -%}
  {%- set alias = dbt_virtual.node_attr(node, 'alias', name) -%}
  {{ return(alias[((name ~ '__') | length):] if alias.startswith(name ~ '__') else '') }}
{%- endmacro %}


{% macro interval_state(nodes, parents) -%}
  {#- {'rows': the recorded rows per table, 'pointers': [table, quality] per parent}: for the tables this run writes
      for `nodes` and for those that `parents` have in this environment. Two statements per registry. -#}
  {%- set tables = {} -%}
  {%- set names = {} -%}
  {%- for node in nodes -%}
    {%- do tables.setdefault(dbt_virtual.physical_schema_for_node(node), []).append(dbt_virtual.interval_table_of(node)[1]) -%}
  {%- endfor -%}
  {%- for parent in parents -%}
    {%- do names.setdefault(dbt_virtual.physical_schema_for_node(parent), {}).update(
      {dbt_virtual.node_attr(parent, 'name', ''): dbt_virtual.node_attr(parent, 'unique_id', '')}) -%}
  {%- endfor -%}
  {%- set state = {'rows': {}, 'pointers': {}} -%}
  {%- for phys_schema, uids in names.items() -%}
    {%- set found = run_query("SELECT model_name, physical_identifier, build_quality FROM "
      ~ dbt_virtual.registry_relation(phys_schema, '_environments')
      ~ " WHERE environment = " ~ dbt_virtual.sql_string_literal(dbt_virtual.get_current_env())
      ~ " AND model_name IN (" ~ dbt_virtual.lease_literals(uids) ~ ")") -%}
    {%- for r in (found.rows if found else []) -%}
      {%- do state['pointers'].update({uids[r[0]]: [r[1], r[2]]}) -%}
      {%- do tables.setdefault(phys_schema, []).append(r[1]) -%}
    {%- endfor -%}
  {%- endfor -%}
  {%- for phys_schema, identifiers in tables.items() -%}
    {%- do state['rows'].update(dbt_virtual.interval_rows(phys_schema, identifiers)) -%}
  {%- endfor -%}
  {{ return(state) }}
{%- endmacro %}


{% macro prepare_intervals() -%}
  {#- on-run-start, after seeding: removes the days this run is about to write and notes them as `pending`. Once per
      run: the CLI's build runs both hooks, and a project's own hook runs first. -#}
  {%- if not execute or (flags.WHICH is defined and flags.WHICH not in ['run', 'build', 'retry'])
        or dbt_virtual.interval_var_names() is none or dbt_virtual.this_run().get('interval_run') is not none -%}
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
  {%- set selected = dbt_virtual.selected_virtual_incrementals() -%}
  {%- set by_schema = {} -%}
  {%- set writing = {} -%}
  {%- set others = {} -%}
  {%- for node in selected if dbt_virtual.records_days(node) -%}
    {%- do by_schema.setdefault(dbt_virtual.physical_schema_for_node(node), []).append(node) -%}
    {%- do writing.update({dbt_virtual.node_attr(node, 'unique_id', ''): node}) -%}
  {%- endfor -%}
  {%- if not writing -%}
    {{ return('') }}
  {%- endif -%}
  {#- Another run can write these while this one reads them; the lease keeps the tables of this run. -#}
  {%- for node in writing.values() -%}
    {%- for parent in dbt_virtual.virtual_ancestors(node)['virtual'] if dbt_virtual.records_days(parent)
          and dbt_virtual.node_attr(parent, 'unique_id', '') not in writing -%}
      {%- do others.update({dbt_virtual.node_attr(parent, 'unique_id', ''): parent}) -%}
    {%- endfor -%}
  {%- endfor -%}
  {%- set locations = {} -%}
  {%- for node in (writing.values() | list) + (others.values() | list) -%}
    {%- do locations.update({dbt_virtual.physical_schema_for_node(node): dbt_virtual.node_location(node)}) -%}
  {%- endfor -%}
  {%- for location in locations.values() -%}
    {%- do dbt_virtual.ensure_registry(location) -%}
  {%- endfor -%}
  {%- set run = dbt_virtual.interval_run() -%}
  {%- set window = run['window'] -%}
  {%- set today = run_started_at.strftime('%Y-%m-%d') -%}
  {%- set state = dbt_virtual.interval_state(writing.values() | list, others.values() | list) -%}

  {%- set writes = [] -%}
  {%- set unknown = [] -%}
  {%- for phys_schema, nodes in by_schema.items() -%}
    {%- set values = [] -%}
    {%- set removed = {'pending': [], 'replaced': [], 'rewritten': []} -%}
    {%- for node in nodes -%}
      {%- set relation, identifier = dbt_virtual.interval_table_of(node) -%}
      {%- set name = dbt_virtual.node_attr(node, 'name', '') -%}
      {%- set fp = dbt_virtual.node_fingerprint_of_alias(node) -%}
      {%- set rows = state['rows'].get(identifier, []) -%}
      {%- set held = dbt_virtual.held_days(rows) -%}
      {%- set exists = adapter.get_relation(database=relation.database, schema=relation.schema, identifier=relation.identifier) is not none -%}
      {%- set replaces = not exists or not dbt_virtual.appends_to_table(node) -%}
      {%- set tracked = dbt_virtual.is_tracked(rows) -%}
      {%- if replaces or tracked -%}
        {%- if window is none and not replaces -%}
          {%- do unknown.append(name) -%}
        {%- endif -%}
        {%- if not tracked -%}
          {%- do values.append(dbt_virtual.interval_value_sql(name, fp, identifier, {'origin': 'tracked'})) -%}
        {%- endif -%}
        {%- if rows | selectattr('origin', 'equalto', 'pending') | list -%}
          {%- do removed['pending'].append(identifier) -%}
        {%- endif -%}
        {%- if replaces and held -%}
          {%- do removed['replaced'].append(identifier) -%}
        {%- elif window is not none -%}
          {%- for row in held -%}
            {#- The run writes today's partial day and later too, so those are removed up to the window's end. -#}
            {%- set rest = dbt_virtual.subtract_days([row['start'], row['end']], window['touched'][0], window['touched'][1]) -%}
            {%- if rest != [[row['start'], row['end']]] -%}
              {%- if identifier not in removed['rewritten'] -%}
                {%- do removed['rewritten'].append(identifier) -%}
              {%- endif -%}
              {%- for r in rest -%}
                {%- do values.append(dbt_virtual.interval_value_sql(name, fp, identifier, dict(row, start=r[0], end=r[1], run_id=none))) -%}
              {%- endfor -%}
            {%- endif -%}
          {%- endfor -%}
        {%- endif -%}
        {%- set start = dbt_virtual.interval_start(node) -%}
        {%- set write_start = [window['whole'][0], start] | max if window is not none else start -%}
        {%- set write_end = [window['whole'][1], today] | min if window is not none else today -%}
        {%- if run['whole_days'] and write_start < write_end -%}
          {%- do values.append(dbt_virtual.interval_value_sql(name, fp, identifier,
            {'origin': 'pending', 'start': write_start, 'end': write_end, 'run_id': invocation_id})) -%}
        {%- endif -%}
      {%- endif -%}
    {%- endfor -%}
    {%- set where = [] -%}
    {%- if removed['pending'] -%}
      {%- do where.append("(origin = 'pending' AND " ~ dbt_virtual.identifiers_sql(removed['pending']) ~ ")") -%}
    {%- endif -%}
    {%- if removed['replaced'] -%}
      {%- do where.append("(origin IN ('built', 'inherited') AND " ~ dbt_virtual.identifiers_sql(removed['replaced']) ~ ")") -%}
    {%- endif -%}
    {%- if removed['rewritten'] -%}
      {%- do where.append("(origin IN ('built', 'inherited') AND start_ts < " ~ dbt_virtual.sql_string_literal(window['touched'][1])
        ~ " AND end_ts > " ~ dbt_virtual.sql_string_literal(window['touched'][0])
        ~ " AND " ~ dbt_virtual.identifiers_sql(removed['rewritten']) ~ ")") -%}
    {%- endif -%}
    {%- do writes.append([phys_schema, where | join(' OR '), values]) -%}
  {%- endfor -%}
  {%- if unknown -%}
    {%- do dbt_virtual.release_build_leases(selected) -%}
    {{ exceptions.raise_compiler_error(
      "dbt-virtual: the days of " ~ (unknown | sort | join(', ')) ~ " are recorded and no window is set, so nothing "
      ~ "says which days this run writes. Set the `interval_vars` (a default at the top level of `vars:` in dbt_project.yml counts), or "
      ~ "rebuild with `--full-refresh`.") }}
  {%- endif -%}
  {%- for write in writes -%}
    {%- do dbt_virtual.write_interval_rows(write[0], write[1], write[2]) -%}
  {%- endfor -%}
  {%- do dbt_virtual.this_run().update({'interval_run': run, 'interval_parents': state}) -%}
{%- endmacro %}


{% macro record_intervals(results) -%}
  {#- on-run-end, after the registry rows, with the results of the models whose lease this run still holds: turns the
      `pending` days of each model that succeeded into `built` ones, as far as what it read was complete. -#}
  {%- if dbt_virtual.interval_var_names() is none -%}
    {{ return('') }}
  {%- endif -%}
  {%- set ran = {} -%}
  {%- set parents = {} -%}
  {%- for r in results if dbt_virtual.records_days(r.node) -%}
    {%- do ran.update({dbt_virtual.node_attr(r.node, 'unique_id', ''): r}) -%}
    {%- for parent in dbt_virtual.virtual_ancestors(r.node)['virtual'] -%}
      {%- do parents.update({dbt_virtual.node_attr(parent, 'unique_id', ''): parent}) -%}
    {%- endfor -%}
  {%- endfor -%}
  {%- if not ran -%}
    {{ return('') }}
  {%- endif -%}
  {%- set nodes = ran.values() | map(attribute='node') | list -%}
  {%- set state = dbt_virtual.interval_state(nodes, parents.values() | list) -%}
  {%- set pending = {} -%}
  {%- set relations = [] -%}
  {%- for uid, r in ran.items() -%}
    {%- set relation, identifier = dbt_virtual.interval_table_of(r.node) -%}
    {%- for row in state['rows'].get(identifier, []) if row['origin'] == 'pending' and row['run_id'] == invocation_id -%}
      {%- do pending.update({uid: row}) -%}
      {%- do relations.append(relation) -%}
    {%- endfor -%}
  {%- endfor -%}
  {%- if not pending -%}
    {{ return('') }}
  {%- endif -%}
  {%- for uid, parent in parents.items() if uid in state['pointers'] and dbt_virtual.records_days(parent) -%}
    {%- set relation = dbt_virtual.interval_table_of(parent)[0] -%}
    {%- do relations.append(api.Relation.create(database=relation.database, schema=relation.schema,
      identifier=state['pointers'][uid][0].split('.')[-1], type='table')) -%}
  {%- endfor -%}
  {%- set times = dbt_virtual.table_times(relations) -%}
  {%- set checked = dbt_virtual.this_run().get('interval_models', []) -%}
  {%- set before = dbt_virtual.this_run().get('interval_parents', {'rows': {}, 'pointers': {}}) -%}
  {%- set writes = {} -%}
  {#- Parents first, so a child sees what this run recorded for them. -#}
  {%- set left = pending.keys() | list -%}
  {%- for _ in range(left | length) if left -%}
    {%- for uid in left | list -%}
      {%- set node = ran[uid].node -%}
      {%- set ancestors = dbt_virtual.virtual_ancestors(node)['virtual'] -%}
      {%- if not (ancestors | map(attribute='unique_id') | select('in', left) | list) -%}
        {%- set row = pending[uid] -%}
        {%- set relation, identifier = dbt_virtual.interval_table_of(node) -%}
        {%- set built = namespace(days=[]) -%}
        {%- if (ran[uid].status | string | lower).split('.')[-1] == 'success' and uid in checked -%}
          {%- set built.days = [[row['start'], row['end']]] -%}
          {%- set lookback = dbt_virtual.interval_declaration(node).get('lookback', 0) | int -%}
          {%- for parent in ancestors -%}
            {%- set parent_uid = dbt_virtual.node_attr(parent, 'unique_id', '') -%}
            {%- set table, quality = state['pointers'].get(parent_uid, [none, none]) -%}
            {%- set rows = state['rows'].get(table, []) if dbt_virtual.records_days(parent) else [] -%}
            {%- if table is none -%}
              {%- set built.days = [] -%}
            {%- elif dbt_virtual.is_tracked(rows) -%}
              {%- set first_read = none if parent_uid in ran else before['rows'].get(table, []) -%}
              {%- set held = [] -%}
              {%- for r in dbt_virtual.held_days(rows, times.get(table, {}).get('created'), first_read) -%}
                {%- do held.append([r['start'], r['end']]) -%}
              {%- endfor -%}
              {%- set built.days = dbt_virtual.intersect_days(built.days,
                dbt_virtual.days_a_child_can_use(held, dbt_virtual.interval_start(parent), lookback)) -%}
            {%- elif quality == 'partial' -%}
              {%- set built.days = [] -%}
            {%- endif -%}
          {%- endfor -%}
        {%- endif -%}
        {%- set write = writes.setdefault(dbt_virtual.physical_schema_for_node(node), {'tables': [], 'values': []}) -%}
        {%- do write['tables'].append(identifier) -%}
        {%- for day in built.days -%}
          {%- set new = {'origin': 'built', 'start': day[0], 'end': day[1], 'created_at': times.get(identifier, {}).get('created')} -%}
          {%- do write['values'].append(dbt_virtual.interval_value_sql(row['model'], row['fingerprint'], identifier, new)) -%}
          {%- do state['rows'][identifier].append(new) -%}
        {%- endfor -%}
        {%- do left.remove(uid) -%}
      {%- endif -%}
    {%- endfor -%}
  {%- endfor -%}
  {%- for phys_schema, write in writes.items() -%}
    {%- do dbt_virtual.write_interval_rows(phys_schema,
      dbt_virtual.identifiers_sql(write['tables']) ~ " AND origin = 'pending' AND run_id = " ~ dbt_virtual.sql_string_literal(invocation_id),
      write['values']) -%}
  {%- endfor -%}
{%- endmacro %}


{% macro clone_source_days(nodes, seed_info, base_env) -%}
  {#- What the registry and the warehouse say about the tables that `nodes` may be cloned from, per physical schema.
      Read before the first clone: a run can write a source while it is being cloned. -#}
  {%- set found = {} -%}
  {%- set sources = {} -%}
  {%- for node in nodes if dbt_virtual.records_days(node) -%}
    {%- set phys_schema = dbt_virtual.physical_schema_for_node(node) -%}
    {%- set relation = dbt_virtual.incremental_table_relation(node, phys_schema) -%}
    {%- set info = seed_info[phys_schema] -%}
    {%- set source = info['base_map'].get(dbt_virtual.node_attr(node, 'name', '')) -%}
    {%- if source and (relation.identifier not in info['registered']
          or adapter.get_relation(database=relation.database, schema=relation.schema, identifier=relation.identifier) is none) -%}
      {%- do sources.setdefault(phys_schema, []).append(source.split('.')[-1]) -%}
    {%- endif -%}
  {%- endfor -%}
  {%- for phys_schema, tables in sources.items() -%}
    {%- set base_loc = seed_info[phys_schema]['base_loc'] -%}
    {%- set schema = base_loc['schema'] if base_loc['cross'] else phys_schema -%}
    {%- set database = base_loc['database'] if base_loc['cross'] else none -%}
    {%- set identifiers = [] -%}
    {%- set relations = [] -%}
    {%- for table in tables -%}
      {%- do identifiers.append(schema ~ '.' ~ table) -%}
      {%- do relations.append(api.Relation.create(database=database or dbt_virtual.active_database(), schema=schema, identifier=table, type='table')) -%}
    {%- endfor -%}
    {%- set has_days = dbt_virtual.registry_has_days(schema, database) -%}
    {%- set rows = dbt_virtual.interval_rows(schema, identifiers, database) if has_days else {} -%}
    {%- set times = dbt_virtual.table_times(relations) -%}
    {%- set written = {} -%}
    {%- for identifier in identifiers if times.get(identifier, {}).get('modified') -%}
      {%- do written.update({identifier: times[identifier]['modified']}) -%}
    {%- endfor -%}
    {%- if not times -%}
      {%- set last = run_query("SELECT physical_identifier, MAX(updated_at) FROM " ~ dbt_virtual.registry_relation(schema, '_environments', database)
        ~ " WHERE environment = " ~ dbt_virtual.sql_string_literal(base_env) ~ " AND " ~ dbt_virtual.identifiers_sql(identifiers)
        ~ " GROUP BY physical_identifier") -%}
      {%- for r in (last.rows if last else []) if r[1] is not none -%}
        {%- do written.update({r[0]: r[1] | string}) -%}
      {%- endfor -%}
    {%- endif -%}
    {%- do found.update({phys_schema: {'schema': schema, 'database': database, 'has_days': has_days, 'rows': rows, 'times': times, 'written': written}}) -%}
  {%- endfor -%}
  {{ return(found) }}
{%- endmacro %}


{% macro inherit_intervals(clones, sources) -%}
  {#- The days of the tables cloned in this run (`clones`: [node, source table name]): those recorded for the source and
      not written since `sources` was read, or, for a source that was never tracked (it is not `partial`, or it would
      not be cloned), every day from `start` that had ended when the warehouse last wrote it (DuckDB, PostgreSQL,
      Databricks: when the base environment last registered it). -#}
  {%- set by_schema = {} -%}
  {%- for node, source in clones if dbt_virtual.records_days(node) -%}
    {%- do by_schema.setdefault(dbt_virtual.physical_schema_for_node(node), []).append([node, source]) -%}
  {%- endfor -%}
  {%- for phys_schema, pairs in by_schema.items() if phys_schema in sources -%}
    {%- set read = sources[phys_schema] -%}
    {%- set identifiers = [] -%}
    {%- set relations = [] -%}
    {%- for node, source in pairs -%}
      {%- do identifiers.append(read['schema'] ~ '.' ~ source) -%}
      {%- do relations.append(dbt_virtual.interval_table_of(node)[0]) -%}
    {%- endfor -%}
    {%- set now = dbt_virtual.interval_rows(read['schema'], identifiers, read['database']) if read['has_days'] else {} -%}
    {%- set times = dbt_virtual.table_times(relations) -%}
    {%- set values = [] -%}
    {%- set tables = [] -%}
    {%- for node, source_table in pairs -%}
      {%- set source = read['schema'] ~ '.' ~ source_table -%}
      {%- set name = dbt_virtual.node_attr(node, 'name', '') -%}
      {%- set fp = dbt_virtual.node_fingerprint_of_alias(node) -%}
      {%- set identifier = dbt_virtual.interval_table_of(node)[1] -%}
      {%- set created_at = times.get(identifier, {}).get('created') -%}
      {%- do tables.append(identifier) -%}
      {%- do values.append(dbt_virtual.interval_value_sql(name, fp, identifier, {'origin': 'tracked'})) -%}
      {%- if dbt_virtual.is_tracked(now.get(source, [])) -%}
        {%- for row in dbt_virtual.held_days(now[source], read['times'].get(source, {}).get('created'), read['rows'].get(source, [])) -%}
          {%- do values.append(dbt_virtual.interval_value_sql(name, fp, identifier, {'origin': 'inherited',
            'start': row['start'], 'end': row['end'], 'recorded_at': row['recorded_at'], 'created_at': created_at})) -%}
        {%- endfor -%}
      {%- elif source in read['written'] -%}
        {%- set start = dbt_virtual.interval_start(node) -%}
        {%- set last = dbt_virtual.parse_day(read['written'][source], false) -%}
        {%- if start < last -%}
          {%- do values.append(dbt_virtual.interval_value_sql(name, fp, identifier, {'origin': 'inherited',
            'start': start, 'end': last, 'recorded_at': read['written'][source], 'created_at': created_at})) -%}
        {%- endif -%}
      {%- endif -%}
    {%- endfor -%}
    {%- do dbt_virtual.write_interval_rows(phys_schema, dbt_virtual.identifiers_sql(tables) ~ " AND origin IS NOT NULL", values) -%}
  {%- endfor -%}
{%- endmacro %}


{% macro table_times(relations) -%}
  {#- {`schema.table`: {'created', 'modified'}} as UTC text, one statement per schema; empty where the warehouse does not
      say (DuckDB, PostgreSQL) or no statement is written for it (Databricks). A later reader ignores the days of a
      table that was replaced by someone who does not record them. -#}
  {%- set schemas = {} -%}
  {%- for relation in relations -%}
    {%- do schemas.setdefault((relation.database, relation.schema), {}).update({relation.identifier | lower: relation.identifier}) -%}
  {%- endfor -%}
  {%- set found = {} -%}
  {%- for place, tables in schemas.items() -%}
    {%- set query = dbt_virtual.table_times_sql(place[0], place[1], tables.values() | list) -%}
    {%- if query -%}
      {%- set rows = run_query(query) -%}
      {%- for r in (rows.rows if rows else []) if (r[0] | lower) in tables -%}
        {%- do found.update({place[1] ~ '.' ~ tables[r[0] | lower]: {
          'created': r[1] | string if r[1] is not none else none, 'modified': r[2] | string if r[2] is not none else none}}) -%}
      {%- endfor -%}
    {%- endif -%}
  {%- endfor -%}
  {{ return(found) }}
{%- endmacro %}


{% macro table_created_at(relation) -%}
  {{ return(dbt_virtual.table_times([relation]).get(relation.schema ~ '.' ~ relation.identifier, {}).get('created')) }}
{%- endmacro %}


{% macro table_times_sql(database, schema, tables) -%}
  {{ return(adapter.dispatch('table_times_sql', 'dbt_virtual')(database, schema, tables)) }}
{%- endmacro %}

{% macro bigquery__table_times_sql(database, schema, tables) -%}
  {{ return("SELECT table_id, CAST(creation_time AS STRING), CAST(TIMESTAMP_MILLIS(last_modified_time) AS STRING) FROM `" ~ database ~ "`.`" ~ schema
    ~ "`.__TABLES__ WHERE table_id IN (" ~ dbt_virtual.lease_literals(tables) ~ ")") }}
{%- endmacro %}

{% macro snowflake__table_times_sql(database, schema, tables) -%}
  {%- set utc = "TO_VARCHAR(CONVERT_TIMEZONE('UTC', %s), 'YYYY-MM-DD HH24:MI:SS.FF3')" -%}
  {{ return("SELECT table_name, " ~ (utc % 'created') ~ ", " ~ (utc % 'last_altered') ~ " FROM " ~ database
    ~ ".INFORMATION_SCHEMA.TABLES WHERE table_schema = UPPER(" ~ dbt_virtual.sql_string_literal(schema)
    ~ ") AND LOWER(table_name) IN (" ~ (dbt_virtual.lease_literals(tables) | lower) ~ ")") }}
{%- endmacro %}

{% macro default__table_times_sql(database, schema, tables) -%}
  {{ return('') }}
{%- endmacro %}
