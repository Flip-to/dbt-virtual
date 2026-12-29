"""Real dbt-duckdb: `plan` reads an `interval` declaration made in a .yml file, and refuses one that cannot hold."""

from __future__ import annotations

import json

import pytest

from test_dbt_duckdb_regressions import make_project  # noqa: F401 - fixture

EVENTS = """{{ config(materialized='incremental', incremental_strategy='delete+insert', unique_key='day') }}
select date '2026-01-01' as day
"""
YML = """version: 2
models:
  - name: events
    config:
      meta:
        dbt_virtual:
          interval: {column: COLUMN, start: "2026-01-01"}
"""


def test_plan_shows_the_fill_kind_of_a_declared_model(make_project, capsys) -> None:  # noqa: F811
    proj = make_project({"events": EVENTS, "totals": "{{ config(materialized='table') }}\nselect 1 as n\n"})
    yml = proj.dir / "models" / "schema.yml"
    yml.write_text(YML.replace("COLUMN", "day"), encoding="utf-8")
    proj.dbt("compile", "--target", "staging")
    capsys.readouterr()

    assert proj.cli("plan", "--env", "staging", "--skip-compile", "--format", "json") == 0
    out = capsys.readouterr().out
    kinds = {n["name"]: n["fill_kind"] for n in json.loads(out[out.index("{") :])["nodes"]}
    assert kinds == {"events": "interval", "totals": "rebuild"}

    yml.write_text(YML.replace("COLUMN", "other"), encoding="utf-8")
    proj.dbt("compile", "--target", "staging")
    with pytest.raises(SystemExit, match="only `unique_key`"):
        proj.cli("plan", "--env", "staging", "--skip-compile")
