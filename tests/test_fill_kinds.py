"""`meta.dbt_virtual.interval` and the fill kind `plan` shows (`docs/specs/20261229_interval_tracking.md`)."""

from __future__ import annotations

from datetime import date

import pytest

from dbt_virtual.intervals import IntervalConfig, IntervalConfigError, fill_kinds, interval_config

DECLARED = {"column": "event_date", "start": "2024-01-01", "lookback": 3}


def _node(name: str = "events", raw: str = "select 1", declared: dict | None = DECLARED, **config) -> dict:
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
    }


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
