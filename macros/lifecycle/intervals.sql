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
    "SELECT physical_identifier, origin, start_ts, end_ts, CAST(recorded_at AS " ~ dbt_virtual.text_type() ~ "), model_name, fingerprint, run_id, table_created_at FROM "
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
  {#- False for a registry without `_intervals`, or whose migration has not reached its last column. -#}
  {%- set relation = adapter.get_relation(database=database or dbt_virtual.active_database(), schema=phys_schema, identifier='_intervals') -%}
  {{ return(relation is not none and 'run_id' in (adapter.get_columns_in_relation(relation) | map(attribute='name') | map('lower') | list)) }}
{%- endmacro %}


{% macro is_tracked(rows) -%}
  {{ return(rows | selectattr('origin', 'equalto', 'tracked') | list | length > 0) }}
{%- endmacro %}


{% macro held_days(rows, created_at=none, before=none) -%}
  {#- The `built` and `inherited` rows among `rows` that describe the table as it is: not those of a table that was
      created again since. With `before`, an earlier read of the same rows: only the days that no run wrote in between,
      which are those still under the same `recorded_at`. -#}
  {%- set held = [] -%}
  {%- set earlier = {} -%}
  {%- for old in before or [] -%}
    {%- do earlier.setdefault((old['origin'], old['recorded_at']), []).append(old) -%}
  {%- endfor -%}
  {%- for row in rows if row['origin'] in ['built', 'inherited']
        and not (created_at and row['created_at'] and row['created_at'] != created_at) -%}
    {%- if before is none -%}
      {%- do held.append(row) -%}
    {%- else -%}
      {%- for old in earlier.get((row['origin'], row['recorded_at']), []) -%}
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
  {#- In chunks: BigQuery refuses a query text over 1 MB, and one table can have a row per day. -#}
  {%- for chunk in values | batch(2000) -%}
    {%- do statements.append(
      "INSERT INTO " ~ table ~ " (model_name, fingerprint, physical_identifier, start_ts, end_ts, recorded_at, origin, table_created_at, run_id) VALUES\n"
      ~ (chunk | join(',\n'))) -%}
  {%- endfor -%}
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
  {#- The fingerprint the registry holds for this table. With CLI/env fingerprints, the one in the physical name. On a
      bare run that alias was generated at parse time, without the parents, so it is the run-time Merkle fingerprint:
      `assert_shared_tables_safe` then tells a rebuild with unchanged parents from one with changed parents. -#}
  {%- set name = dbt_virtual.node_attr(node, 'name', '') -%}
  {%- set alias = dbt_virtual.node_attr(node, 'alias', name) -%}
  {%- if alias.startswith(name ~ '__') and name in dbt_virtual.get_precomputed_fps() -%}
    {{ return(alias[((name ~ '__') | length):]) }}
  {%- endif -%}
  {{ return(dbt_virtual.runtime_fingerprint(node)) }}
{%- endmacro %}


{% macro has_own_window_default(node) -%}
  {#- Whether the model's own code falls back to a narrower window when an interval var is not set: `var('x', <default>)`,
      `var('x') or <default>`, `var('x') | default(<default>)`. No fallback, or a date that cuts nothing (at or before
      the declared start, or today and later for the end), is fine. Macros and `if` blocks are not looked at. -#}
  {%- set names = dbt_virtual.interval_var_names() -%}
  {%- set code = modules.re.sub('[ \t\r\n]+', ' ', dbt_virtual.node_attr(node, 'raw_code', '') or '') -%}
  {%- set found = namespace(narrower=false) -%}
  {%- for bound in ['start', 'end'] -%}
    {%- set call = 'var[(] ?["\']' ~ modules.re.escape(names[bound]) ~ '["\'] ?(?:, ?(?:default ?= ?)?([^)]*))?[)]' -%}
    {%- for match in modules.re.finditer(call ~ ' ?(?:or (?!var|not )([^ })]+)|[|] ?(?:default|d)[(]([^,)]*))?', code) -%}
      {%- for fallback in match.groups() if (fallback or '') | trim not in ['', 'none', 'None', '""', "''"] -%}
        {%- set date = modules.re.match('["\']([0-9]{4}-[0-9]{2}-[0-9]{2})["\'] ?$', fallback | trim) -%}
        {%- if not date or (bound == 'start' and date.group(1) > dbt_virtual.interval_start(node))
              or (bound == 'end' and date.group(1) < run_started_at.strftime('%Y-%m-%d')) -%}
          {%- set found.narrower = true -%}
        {%- endif -%}
      {%- endfor -%}
    {%- endfor -%}
  {%- endfor -%}
  {{ return(found.narrower) }}
{%- endmacro %}


{% macro check_interval_inputs(nodes) -%}
  {#- Stops the run before it leases or writes anything when the window or a `start` cannot be read, or when a model
      has its own default for a window var: only that model sees it, so the run would look like one over every day. -#}
  {%- set names = dbt_virtual.interval_var_names() -%}
  {%- if names is none -%}
    {{ return('') }}
  {%- endif -%}
  {%- set window = dbt_virtual.interval_window() -%}
  {%- set defaulted = [] -%}
  {%- for node in nodes if dbt_virtual.records_days(node) -%}
    {%- do dbt_virtual.interval_start(node) -%}
    {%- if window is none and dbt_virtual.has_own_window_default(node) -%}
      {%- do defaulted.append(dbt_virtual.node_attr(node, 'name', '')) -%}
    {%- endif -%}
  {%- endfor -%}
  {%- if defaulted -%}
    {{ exceptions.raise_compiler_error(
      "dbt-virtual: no window is set, and " ~ (defaulted | sort | join(', ')) ~ " give(s) var('" ~ names['start'] ~ "') or var('" ~ names['end']
      ~ "') a default of its own, which only that model sees. Nothing was written. Set the default at the top level of `vars:` in "
      ~ "dbt_project.yml instead (`none` in the model is fine).") }}
  {%- endif -%}
{%- endmacro %}


{% macro rebuilt_from_window(node) -%}
  {#- A virtual parent without days that is written whole each time from code that names a window var: with a default
      window in dbt_project.yml it holds only that window, and the registry calls it `full`. -#}
  {%- set code = dbt_virtual.node_attr(node, 'raw_code', '') or '' -%}
  {%- set names = dbt_virtual.interval_var_names() -%}
  {{ return(not dbt_virtual.appends_to_table(node) and (names['start'] in code or names['end'] in code)) }}
{%- endmacro %}


{% macro parents_as_read(parents, built_here=[]) -%}
  {#- {unique_id: {'table', 'quality', 'rows'}} of the virtual `parents` that this environment has now, in the version this
      project compiles to. A parent in another version is left out: `ref()` can read either one (`--defer`,
      `ref_resolution`), and the child's own version stands for the other one anyway. `built_here`: unique ids this run
      built. Two statements per registry. -#}
  {%- set names = {} -%}
  {%- for parent in parents -%}
    {%- do names.setdefault(dbt_virtual.physical_schema_for_node(parent), {}).update({dbt_virtual.node_attr(parent, 'name', ''): parent}) -%}
  {%- endfor -%}
  {%- set found = {} -%}
  {%- for phys_schema, by_name in names.items() -%}
    {%- set pointers = run_query("SELECT model_name, physical_identifier, build_quality, fingerprint FROM "
      ~ dbt_virtual.registry_relation(phys_schema, '_environments')
      ~ " WHERE environment = " ~ dbt_virtual.sql_string_literal(dbt_virtual.get_current_env())
      ~ " AND model_name IN (" ~ dbt_virtual.lease_literals(by_name) ~ ")") -%}
    {%- set tables = [] -%}
    {%- for r in (pointers.rows if pointers else []) -%}
      {%- set parent = by_name[r[0]] -%}
      {%- set is_table = dbt_virtual.node_attr(dbt_virtual.node_attr(parent, 'config', {}), 'materialized', '') in ['table', 'incremental'] -%}
      {%- set current = r[1] == dbt_virtual.interval_table_of(parent)[1] if is_table else r[3] == dbt_virtual.runtime_fingerprint(parent) -%}
      {%- if current or dbt_virtual.node_attr(parent, 'unique_id', '') in built_here -%}
        {%- do found.update({dbt_virtual.node_attr(parent, 'unique_id', ''): {'table': r[1], 'quality': r[2], 'rows': []}}) -%}
        {%- if dbt_virtual.records_days(parent) -%}
          {%- do tables.append(r[1]) -%}
        {%- endif -%}
      {%- endif -%}
    {%- endfor -%}
    {%- set rows = dbt_virtual.interval_rows(phys_schema, tables) -%}
    {%- for read in found.values() if read['table'] in rows -%}
      {%- do read.update({'rows': rows[read['table']]}) -%}
    {%- endfor -%}
  {%- endfor -%}
  {{ return(found) }}
{%- endmacro %}


{% macro note_interval_parents() -%}
  {#- on-run-start, once the views of reused models are in place: what the parents that this run does not build hold
      before the models read them. Another run can write them meanwhile, so `record_intervals` reads them again. -#}
  {%- set writing = dbt_virtual.this_run().get('interval_writing') -%}
  {%- if not writing -%}
    {{ return('') }}
  {%- endif -%}
  {%- set others = {} -%}
  {%- for node in writing -%}
    {%- for parent in dbt_virtual.virtual_ancestors(node)['virtual']
          if selected_resources is not defined or dbt_virtual.node_attr(parent, 'unique_id', '') not in selected_resources -%}
      {%- do others.update({dbt_virtual.node_attr(parent, 'unique_id', ''): parent}) -%}
    {%- endfor -%}
  {%- endfor -%}
  {%- set locations = {} -%}
  {%- for parent in others.values() -%}
    {%- do locations.update({dbt_virtual.physical_schema_for_node(parent): dbt_virtual.node_location(parent)}) -%}
  {%- endfor -%}
  {%- for location in locations.values() -%}
    {%- do dbt_virtual.ensure_registry(location) -%}
  {%- endfor -%}
  {%- do dbt_virtual.this_run().update({'interval_parents': dbt_virtual.parents_as_read(others.values() | list)}) -%}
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
  {%- do dbt_virtual.check_interval_inputs(selected) -%}
  {%- set writing = [] -%}
  {%- set by_schema = {} -%}
  {%- for node in selected if dbt_virtual.records_days(node) -%}
    {%- set phys_schema = dbt_virtual.physical_schema_for_node(node) -%}
    {%- if phys_schema not in by_schema -%}
      {%- do dbt_virtual.ensure_registry(dbt_virtual.node_location(node)) -%}
    {%- endif -%}
    {%- do by_schema.setdefault(phys_schema, []).append(node) -%}
    {%- do writing.append(node) -%}
  {%- endfor -%}
  {%- if not writing -%}
    {{ return('') }}
  {%- endif -%}
  {%- set run = dbt_virtual.interval_run() -%}
  {%- set window = run['window'] -%}
  {%- set today = run_started_at.strftime('%Y-%m-%d') -%}

  {%- set writes = [] -%}
  {%- set unknown = [] -%}
  {%- for phys_schema, nodes in by_schema.items() -%}
    {%- set identifiers = [] -%}
    {%- for node in nodes -%}
      {%- do identifiers.append(dbt_virtual.interval_table_of(node)[1]) -%}
    {%- endfor -%}
    {%- set recorded = dbt_virtual.interval_rows(phys_schema, identifiers) -%}
    {%- set values = [] -%}
    {%- set removed = {'pending': [], 'replaced': [], 'rewritten': []} -%}
    {%- for node in nodes -%}
      {%- set relation, identifier = dbt_virtual.interval_table_of(node) -%}
      {%- set name = dbt_virtual.node_attr(node, 'name', '') -%}
      {%- set fp = dbt_virtual.node_fingerprint_of_alias(node) -%}
      {%- set rows = recorded.get(identifier, []) -%}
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
  {%- do dbt_virtual.this_run().update({'interval_run': run, 'interval_writing': writing}) -%}
{%- endmacro %}


{% macro record_intervals(results) -%}
  {#- on-run-end, after the registry rows, with the results of the models whose lease this run still holds: turns the
      `pending` days of each model that succeeded into `built` ones, as far as what it read was complete. -#}
  {%- if dbt_virtual.interval_var_names() is none -%}
    {{ return('') }}
  {%- endif -%}
  {%- set ran = {} -%}
  {%- set parents = {} -%}
  {%- set built_here = [] -%}
  {%- for r in results -%}
    {%- do built_here.append(dbt_virtual.node_attr(r.node, 'unique_id', '')) -%}
  {%- endfor -%}
  {%- for r in results if dbt_virtual.records_days(r.node) -%}
    {%- do ran.update({dbt_virtual.node_attr(r.node, 'unique_id', ''): r}) -%}
    {%- for parent in dbt_virtual.virtual_ancestors(r.node)['virtual'] -%}
      {%- do parents.update({dbt_virtual.node_attr(parent, 'unique_id', ''): parent}) -%}
    {%- endfor -%}
  {%- endfor -%}
  {%- if not ran -%}
    {{ return('') }}
  {%- endif -%}
  {%- set by_schema = {} -%}
  {%- for r in ran.values() -%}
    {%- do by_schema.setdefault(dbt_virtual.physical_schema_for_node(r.node), []).append(dbt_virtual.interval_table_of(r.node)[1]) -%}
  {%- endfor -%}
  {%- set recorded = {} -%}
  {%- for phys_schema, identifiers in by_schema.items() -%}
    {%- do recorded.update(dbt_virtual.interval_rows(phys_schema, identifiers)) -%}
  {%- endfor -%}
  {%- set pending = {} -%}
  {%- set relations = [] -%}
  {%- for uid, r in ran.items() -%}
    {%- set relation, identifier = dbt_virtual.interval_table_of(r.node) -%}
    {%- for row in recorded.get(identifier, []) if row['origin'] == 'pending' and row['run_id'] == invocation_id -%}
      {%- do pending.update({uid: row}) -%}
      {%- do relations.append(relation) -%}
    {%- endfor -%}
  {%- endfor -%}
  {%- if not pending -%}
    {{ return('') }}
  {%- endif -%}
  {%- set now = dbt_virtual.parents_as_read(parents.values() | list, built_here) -%}
  {%- for uid, parent in parents.items() if uid in now and dbt_virtual.records_days(parent) -%}
    {%- do relations.append(dbt_virtual.interval_table_of(parent)[0]) -%}
  {%- endfor -%}
  {%- set times = dbt_virtual.table_times(relations) -%}
  {%- set checked = dbt_virtual.this_run().get('interval_models', []) -%}
  {%- set before = dbt_virtual.this_run().get('interval_parents', {}) -%}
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
            {%- set read = now.get(parent_uid) -%}
            {%- set first = read if parent_uid in built_here else before.get(parent_uid) -%}
            {%- if not read or not first or read['table'] != first['table'] -%}
              {%- set built.days = [] -%}
            {%- elif dbt_virtual.is_tracked(read['rows']) -%}
              {%- set held = [] -%}
              {%- for r in dbt_virtual.held_days(read['rows'], times.get(read['table'], {}).get('created'), none if parent_uid in built_here else first['rows']) -%}
                {%- do held.append([r['start'], r['end']]) -%}
              {%- endfor -%}
              {%- set built.days = dbt_virtual.intersect_days(built.days,
                dbt_virtual.days_a_child_can_use(held, dbt_virtual.interval_start(parent), lookback)) -%}
            {%- elif 'partial' in [read['quality'], first['quality']]
                  or (dbt_virtual.rebuilt_from_window(parent) and (parent_uid not in built_here or dbt_virtual.interval_window() is not none)) -%}
              {%- set built.days = [] -%}
            {%- endif -%}
          {%- endfor -%}
        {%- endif -%}
        {%- set write = writes.setdefault(dbt_virtual.physical_schema_for_node(node), {'tables': [], 'values': []}) -%}
        {%- do write['tables'].append(identifier) -%}
        {%- for day in built.days -%}
          {%- set new = {'origin': 'built', 'start': day[0], 'end': day[1], 'created_at': times.get(identifier, {}).get('created')} -%}
          {%- do write['values'].append(dbt_virtual.interval_value_sql(row['model'], row['fingerprint'], identifier, new)) -%}
          {%- if uid in now -%}
            {%- do now[uid]['rows'].append(new) -%}
          {%- endif -%}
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


{% macro clone_source_days(nodes, seed_info) -%}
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
    {%- do found.update({phys_schema: {'schema': schema, 'database': database, 'has_days': has_days, 'rows': rows, 'times': dbt_virtual.table_times(relations)}}) -%}
  {%- endfor -%}
  {{ return(found) }}
{%- endmacro %}


{% macro inherit_intervals(clones, sources) -%}
  {#- The days of the tables cloned in this run (`clones`: [node, source table name]): those recorded for the source and
      not written since `sources` was read. A source that was never tracked is trusted as complete (it is not
      `partial`, or it would not be cloned) from its first day with rows (not before `start`) to the day before the last. The time
      a table was written or registered would not do: a promotion, a clone or a new description moves it too. -#}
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
    {%- set untracked = [] -%}
    {%- for node, source in pairs if not dbt_virtual.is_tracked(now.get(read['schema'] ~ '.' ~ source, [])) -%}
      {%- do untracked.append(node) -%}
    {%- endfor -%}
    {%- set with_rows = dbt_virtual.days_with_rows(untracked) -%}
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
      {%- elif identifier in with_rows -%}
        {%- set start = [with_rows[identifier][0], dbt_virtual.interval_start(node)] | max -%}
        {%- set end = [with_rows[identifier][1], run_started_at.strftime('%Y-%m-%d')] | min -%}
        {%- set modified = read['times'].get(source, {}).get('modified') -%}
        {%- if modified -%}
          {%- set end = [end, dbt_virtual.parse_day(modified, false)] | min -%}
        {%- endif -%}
        {%- if start < end -%}
          {%- do values.append(dbt_virtual.interval_value_sql(name, fp, identifier, {'origin': 'inherited',
            'start': start, 'end': end, 'recorded_at': end, 'created_at': created_at})) -%}
        {%- endif -%}
      {%- endif -%}
    {%- endfor -%}
    {%- do dbt_virtual.write_interval_rows(phys_schema, dbt_virtual.identifiers_sql(tables) ~ " AND origin IS NOT NULL", values) -%}
  {%- endfor -%}
{%- endmacro %}


{% macro days_with_rows(nodes) -%}
  {#- {`schema.table`: [first, last] day of `interval.column` in the table, from its `start`}, in one statement per
      schema on BigQuery (partition metadata) and one in all elsewhere. -#}
  {%- set found = {} -%}
  {%- for sql in dbt_virtual.days_with_rows_sql(nodes) if nodes -%}
    {%- set rows = run_query(sql) -%}
    {%- for r in (rows.rows if rows else []) if r[1] is not none -%}
      {%- do found.update({r[0]: [dbt_virtual.parse_day(r[1], true), dbt_virtual.parse_day(r[2], false)]}) -%}
    {%- endfor -%}
  {%- endfor -%}
  {{ return(found) }}
{%- endmacro %}


{% macro days_with_rows_sql(nodes) -%}
  {{ return(adapter.dispatch('days_with_rows_sql', 'dbt_virtual')(nodes)) }}
{%- endmacro %}

{% macro bigquery__days_with_rows_sql(nodes) -%}
  {#- An `interval` model is partitioned by day on `interval.column`, so the partition ids say it without a scan. -#}
  {%- set schemas = {} -%}
  {%- for node in nodes -%}
    {%- set relation, _ = dbt_virtual.interval_table_of(node) -%}
    {%- do schemas.setdefault((relation.database, relation.schema), []).append("(p.table_name = " ~ dbt_virtual.sql_string_literal(relation.identifier)
      ~ " AND p.partition_id >= " ~ dbt_virtual.sql_string_literal(dbt_virtual.interval_start(node) | replace('-', '')) ~ ")") -%}
  {%- endfor -%}
  {%- set statements = [] -%}
  {%- for place, tables in schemas.items() -%}
    {%- do statements.append("SELECT CONCAT(" ~ dbt_virtual.sql_string_literal(place[1] ~ '.') ~ ", p.table_name), MIN(p.partition_id) AS first_day, MAX(p.partition_id) AS last_day FROM `"
      ~ place[0] ~ "`.`" ~ place[1] ~ "`.INFORMATION_SCHEMA.PARTITIONS AS p WHERE p.total_rows > 0 AND p.partition_id NOT IN ('__NULL__', '__UNPARTITIONED__') AND ("
      ~ (tables | join(' OR ')) ~ ") GROUP BY p.table_name") -%}
  {%- endfor -%}
  {{ return(statements) }}
{%- endmacro %}

{% macro default__days_with_rows_sql(nodes) -%}
  {%- set selects = [] -%}
  {%- for node in nodes -%}
    {%- set relation, identifier = dbt_virtual.interval_table_of(node) -%}
    {%- set column = dbt_virtual.interval_declaration(node)['column'] -%}
    {%- do selects.append("SELECT " ~ dbt_virtual.sql_string_literal(identifier) ~ " AS physical_identifier, CAST(MIN(" ~ column ~ ") AS " ~ dbt_virtual.text_type()
      ~ ") AS first_day, CAST(MAX(" ~ column ~ ") AS " ~ dbt_virtual.text_type() ~ ") AS last_day FROM " ~ relation
      ~ " WHERE " ~ column ~ " >= " ~ dbt_virtual.sql_string_literal(dbt_virtual.interval_start(node))) -%}
  {%- endfor -%}
  {{ return([selects | join(' UNION ALL ')]) }}
{%- endmacro %}


{% macro text_type() -%}
  {{ return(adapter.dispatch('text_type', 'dbt_virtual')()) }}
{%- endmacro %}

{% macro bigquery__text_type() -%}
  {{ return('STRING') }}
{%- endmacro %}

{% macro databricks__text_type() -%}
  {{ return('STRING') }}
{%- endmacro %}

{% macro default__text_type() -%}
  {{ return('VARCHAR') }}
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
