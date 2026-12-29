"""`interval` records nothing below a model that dbt-virtual does not build."""

from __future__ import annotations

from dbt_virtual.intervals import below_unmanaged


def _node(virtual: bool, *parents: str, materialized: str = "table") -> dict:
    return {
        "resource_type": "model",
        "config": {"materialized": materialized, "meta": {"virtual_env": virtual}},
        "depends_on": {"nodes": list(parents)},
    }


def test_an_unmanaged_model_any_level_up_counts_and_ephemeral_is_passed_through() -> None:
    nodes = {
        "model.p.raw": _node(False, materialized="view"),
        "model.p.eph": _node(False, materialized="ephemeral"),
        "model.p.mid": _node(True, "model.p.raw"),
        "model.p.child": _node(True, "model.p.mid"),
        "model.p.clean": _node(True, "model.p.eph", "source.p.s"),
    }
    assert below_unmanaged({"nodes": nodes}, "model.p.child")
    assert not below_unmanaged({"nodes": nodes}, "model.p.clean")
