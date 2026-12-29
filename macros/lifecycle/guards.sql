{#-
  Promotion guards: an incomplete table must never reach a target environment.

  - `build_quality()`        'partial' for a windowed / `--empty` build, else 'full'.
  - `set_build_quality_sql`  marks the pointer and release rows a build just wrote.
  - `seal_release_sql`       marks a release sealed once `dbt build` finished for all of it.
  - `promotion_guard_problems` fingerprint / partial / sealed checks used by `virtual_promote`.
  - `partition_coverage_sql` BigQuery partition comparison used by `virtual_audit`.
-#}

{% macro build_partial_reasons() -%}
  {#- Why this dbt invocation builds only part of the data. Empty list = a full build. -#}
  {%- set cfg = dbt_virtual.get_config() -%}
  {%- set reasons = [] -%}
  {%- if flags is defined and flags.EMPTY -%}
    {%- do reasons.append('dbt --empty') -%}
  {%- endif -%}
  {%- for var_name in (cfg.get('partial_build_vars') or []) -%}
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


{% macro build_quality() -%}
  {#- Of the tables this invocation builds; a REUSE pointer keeps its table's (`virtual_sync_reused_views`).
      TECH_DEBT(partial_run_can_overwrite_a_full_table): written only after the table is.
      Dates in `--vars` are judged per object: see `object_build_quality`. -#}
  {{ return('partial' if (dbt_virtual.build_partial_reasons() | length) > 0 else 'full') }}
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


{% macro date_window_vars() -%}
  {#-
    Names of the `--vars` whose value holds a date: the package cannot know which vars are windows, so any date
    counts unless the var is listed in `complete_build_vars`. The `_dbt_virtual_*` vars are the package's own
    (a release id can look like a date).
    DECISION(dates_in_vars_make_new_objects_partial).
  -#}
  {%- set given = invocation_args_dict.get('vars') if invocation_args_dict is defined else none -%}
  {%- if given is string -%}
    {%- set given = fromyaml(given) -%}
  {%- endif -%}
  {%- if given is not mapping -%}
    {{ return([]) }}
  {%- endif -%}
  {%- set complete = dbt_virtual.get_config().get('complete_build_vars') or [] -%}
  {%- set found = [] -%}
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
    What the registry says before this run writes, for `object_build_quality`: `pointers` (environment rows, read
    only when `--vars` hold a date) and `tables` ({physical table: latest quality}, read when a node appends to its
    table or a date is given).
  -#}
  {%- set dated = (dbt_virtual.date_window_vars() | length) > 0 -%}
  {%- set appends = false -%}
  {%- for node in nodes if dbt_virtual.appends_to_table(node) -%}
    {%- set appends = true -%}
  {%- endfor -%}
  {%- set pointers = [] -%}
  {%- if dated -%}
    {%- set rows = run_query(
      "SELECT model_name, resource_type, fingerprint, physical_identifier, build_quality FROM "
      ~ dbt_virtual.registry_relation(phys_schema, '_environments')
    ) -%}
    {%- set pointers = rows.rows if rows else [] -%}
  {%- endif -%}
  {{ return({
    'pointers': pointers,
    'tables': dbt_virtual.physical_table_quality(phys_schema) if (dated or appends) else {}
  }) }}
{%- endmacro %}


{% macro object_build_quality(registry, node, resource_type, fingerprint, physical_identifier) -%}
  {#-
    `build_quality` of one object this run wrote.
    An append to a `partial` table leaves it `partial`: only a rebuild of the whole table (`--full-refresh`, a
    `table` model) makes it `full`.
    With dates in `--vars`, an object the run creates is `partial`. It stays `full` when the run only added to a
    complete one: an incremental table that an environment already points at as complete, or a view / routine whose
    fingerprint an environment already holds as complete. Only pointers prove that an object existed: `gc` keeps
    every table a pointer names, not every table a release row names.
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
