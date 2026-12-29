"""`meta.dbt_virtual.interval` and the fill kind `plan` shows (`docs/specs/20261229_interval_tracking.md`)."""

from __future__ import annotations

from datetime import date

import pytest

from dbt_virtual.intervals import (
    IntervalConfig,
    IntervalConfigError,
    fill_kinds,
    interval_config,
    interval_vars,
    interval_writers,
    merge_ranges,
)

DECLARED = {"column": "event_date", "start": "2024-01-01", "lookback": 3}


def _node(name: str = "events", raw: str = "select 1", declared: object = DECLARED, node: dict | None = None, **config) -> dict:
    return {
        "unique_id": f"model.p.{name}",
        "name": name,
        "resource_type": "model",
        "raw_code": raw,
        "config": {
            "virtual_env": True,
            "materialized": "incremental",
            "incremental_strategy": "insert_overwrite",
            "partition_by": {"field": "event_date", "data_type": "date"},
            "meta": {"dbt_virtual": {"interval": declared}} if declared is not None else {},
            **config,
        },
        **(node or {}),
    }


BY_DAY = {"incremental_strategy": "delete+insert", "unique_key": "event_date"}


def test_the_three_fill_kinds() -> None:
    nodes = [
        _node("daily"),
        _node("deleted", incremental_strategy="delete+insert", unique_key="event_date", partition_by=None),
        _node("merged", declared=None, incremental_strategy="merge"),
        _node("whole", declared=None, materialized="table"),
        _node("shown", declared=None, materialized="view"),
    ]
    assert fill_kinds({"nodes": {n["unique_id"]: n for n in nodes}}) == {
        "model.p.daily": "interval",
        "model.p.deleted": "interval",
        "model.p.merged": "preview_only",
        "model.p.whole": "rebuild",
    }
    assert interval_config(nodes[0]) == IntervalConfig("event_date", date(2024, 1, 1), 3)


@pytest.mark.parametrize(
    ("node", "reason"),
    [
        (_node(materialized="table"), "only incremental"),
        (_node(declared={"column": "event_date"}), "`column` and `start`"),
        (_node(declared={**DECLARED, "start": "2024"}), "not a date"),
        (_node(declared={**DECLARED, "lookback": -1}), "`lookback`"),
        (_node(incremental_strategy="merge"), "does not replace whole days"),
        (_node(incremental_strategy=None), "does not replace whole days"),
        (_node(partition_by={"field": "other"}), "partitioned by `event_date`"),
        (_node(partition_by={"field": "event_date", "granularity": "month"}), "not days"),
        (_node(partition_by={"field": "event_date", "data_type": "timestamp", "granularity": "hour"}), "not days"),
        (_node(partition_by={"field": "event_date", "data_type": "int64", "range": {"start": 0, "end": 9, "interval": 1}}), "not days"),
        (_node(partition_by={"field": "event_date", "data_type": "int64"}), "not days"),
        (_node(**BY_DAY, incremental_predicates=["id > 1"]), "`incremental_predicates`"),
        (_node(**BY_DAY, node={"columns": {"EVENT_DATE": {"data_type": "TIMESTAMP"}}}), "not a date"),
        (_node(partitions=["current_date()"]), "fixed list of `partitions`"),
        (_node(**{"post-hook": "{{ dbt_virtual.x() }} delete from {{ f(this) }}"}), "`this`"),
        (_node(**{"post-hook": "{{ dbt_virtual.x() ~ f(this) }}"}), "`this`"),
        (_node(declared={**DECLARED, "look_back": 3}), "unknown setting.*look_back"),
        (_node(declared={}), "`column` and `start`"),
        (_node(declared={**DECLARED, "start": "20240101"}), "not a date"),
        (_node(declared={**DECLARED, "start": "2024-1-1"}), "not a date"),
        (_node(meta={"dbt_virtual": {"interval": None}}), "`column` and `start`"),
        (_node(meta={"dbt_virtual": "interval"}), "must be a mapping"),
        (_node(raw="{{ newest({'a': {'b': 1}}, this) }} select 1"), "`this`"),
        (_node(raw="{% set x = {'a': '}}'} %}{{ {'a': 1}.a }} from {{ this }}"), "`this`"),
        (_node(raw="def model(dbt, s):\n    return s.sql(f'select max(d) from {dbt.this}')", node={"language": "python"}), "`this`"),
        (_node(**{"pre-hook": "{{ dbt_virtual.x() }}; delete from {{ this }} where true"}), "`this`"),
        (_node(incremental_strategy="delete+insert", unique_key=["event_date", "id"]), "only `unique_key`"),
        (_node(partition_expiration_days=30), "would drop days"),
        (_node(raw="select 1 {% if is_incremental() %} where d > (select max(d) from {{ this }}) {% endif %}"), "`this`"),
        (_node(raw="{% set newest = latest(this) %} select 1"), "`this`"),
        (_node(**{"pre-hook": [{"sql": "delete from {{ this }} where true"}]}), "`this`"),
    ],
)
def test_a_declaration_that_cannot_hold_is_refused(node: dict, reason: str) -> None:
    with pytest.raises(IntervalConfigError, match=reason):
        interval_config(node)


def test_insert_overwrite_counts_only_where_it_replaces_partitions() -> None:
    node = _node()
    manifest = {"metadata": {"adapter_type": "snowflake"}, "nodes": {node["unique_id"]: node}}
    with pytest.raises(IntervalConfigError, match="on snowflake"):
        fill_kinds(manifest)
    assert fill_kinds({**manifest, "metadata": {"adapter_type": "bigquery"}}) == {node["unique_id"]: "interval"}
    assert interval_config(_node(partition_by=["event_date"]), adapter_type="databricks")


def test_databricks_partitions_are_the_values_of_the_column() -> None:
    node = _node(partition_by="event_date", node={"columns": {"event_date": {"data_type": "timestamp"}}})
    with pytest.raises(IntervalConfigError, match="is not a date"):
        interval_config(node, adapter_type="databricks")


@pytest.mark.parametrize("raw", ["{% raw %}{{ this }}{% endraw %} select 1", "{{ f(this=1) }} select 1"])
def test_text_and_argument_names_are_not_self_reads(raw: str) -> None:
    assert interval_config(_node(raw=raw))


def test_interval_vars_names_two_vars() -> None:
    assert interval_vars({}) is None
    assert interval_vars({"interval_vars": {"start": "from_day", "end": "to_day"}}) == ("from_day", "to_day")
    for wrong in ("from_day", {"start": "a"}, {"start": "a", "end": "a"}, {"start": "a", "end": "{{ b }}"}, {"start": "a", "end": "b", "x": 1}):
        with pytest.raises(IntervalConfigError, match="interval_vars must be"):
            interval_vars({"interval_vars": wrong})


def test_this_as_text_is_not_a_self_reference() -> None:
    raw = "select this, '{{ \"this\" }}' as label {# reads {{ this }} no more #} from {{ ref('this_table') }}"
    assert interval_config(_node(raw=raw, **{"post-hook": [{"sql": "{{ dbt_virtual.sync_env_view() }}"}]}))


def test_companion_state_decides_the_window_of_the_models_it_tracks() -> None:
    node = _node()
    node["tags"] = ["manifest"]
    for entries in ([{"table": "m"}], {"table": "m", "tag": "manifest"}, [{"table": "m", "models": ["events"]}]):
        with pytest.raises(IntervalConfigError, match="companion state"):
            interval_config(node, companion_state=entries)
    assert interval_config(node, companion_state=[{"table": "m", "models": ["other"]}])
    with pytest.raises(IntervalConfigError, match="with Jinja"):
        interval_config(node, companion_state=[{"table": "m", "models": ["{{ target.name }}"]}])
    assert interval_config(node, companion_state=[{"table": "{{ target.schema }}.m", "models": ["other"]}])


def test_interval_writers_is_a_list_of_environment_names() -> None:
    assert interval_writers({}) is None
    assert interval_writers({"interval_writers": ["prod", "staging"]}) == ["prod", "staging"]
    for wrong in ("prod", {"prod": 1}, [""], [1]):
        with pytest.raises(IntervalConfigError, match="interval_writers"):
            interval_writers({"interval_writers": wrong})


def test_merge_ranges_joins_overlapping_and_touching_ranges() -> None:
    day = date.fromisoformat
    ranges = [["2026-01-05", "2026-01-07"], ["2026-01-01", "2026-01-03"], ["2026-01-03", "2026-01-04"]]
    assert merge_ranges(ranges + [["2026-01-06", "2026-01-09"]]) == [
        (day("2026-01-01"), day("2026-01-04")),
        (day("2026-01-05"), day("2026-01-09")),
    ]
