"""Real dbt-duckdb: partial `table` models under `promote --fill`, and missing days in `plan` and `rollback`."""

from __future__ import annotations

import duckdb
import pytest

from tests.test_dbt_duckdb_promote_fill import ON, _models, _promote, _window
from tests.test_dbt_duckdb_regressions import Project


def _with_tables() -> dict[str, str]:
    """`totals` reads an interval table; `daily` is an interval table that reads `totals`."""
    models = _models("v")
    models["totals"] = "{{ config(materialized='table') }}\nselect count(*) as n from {{ ref('child') }}\n"
    models["daily"] = models["parent"].replace(
        "from (select", "from (select * from {{ ref('totals') }}) as t, (select", 1
    ).replace("select day, 'v' as v", "select day, t.n", 1)
    return models


def test_fill_rebuilds_partial_tables_between_the_days_above_and_below_them(
    tmp_path, capfd: pytest.CaptureFixture
) -> None:
    p = Project(tmp_path, _with_tables(), project_yml=ON)
    assert p.cli("build", "--env", "staging", "--release", "r1", "--vars", _window(0, 3)) == 0
    capfd.readouterr()
    assert _promote(p, "r1", "--fill", "--dry-run") == 0
    assert "rebuild whole: totals" in capfd.readouterr().out

    assert _promote(p, "r1", "--fill") == 0
    assert p.query("select n from analytics.totals") == [(10,)]
    assert p.query("select count(*), min(n), max(n) from analytics.daily") == [(10, 10, 10)]


def test_plan_and_rollback_list_the_days_an_environment_misses(tmp_path, capfd: pytest.CaptureFixture) -> None:
    p = Project(tmp_path, _models("old"), project_yml=ON)
    assert p.cli("build", "--env", "staging", "--release", "r1", "--vars", _window(0, 3)) == 0
    capfd.readouterr()
    assert p.cli("plan", "--env", "staging") == 0
    out = capfd.readouterr().out
    assert "parent misses" in out and "(7 day(s))" in out

    assert _promote(p, "r1", "--fill") == 0
    p.write_models(_models("new"))
    assert p.cli("build", "--env", "staging", "--release", "r2", "--vars", _window(0, 10)) == 0
    assert _promote(p, "r2") == 0
    # Days leave r1's table after it was replaced: the rollback still moves the views, and says so.
    with duckdb.connect(p.db_path) as con:
        con.execute(
            "delete from analytics_physical._intervals where origin = 'built' and physical_identifier in "
            "(select physical_identifier from analytics_physical._releases where release_id = 'r1')"
        )
    capfd.readouterr()
    assert p.cli("rollback", "--env", "prod") == 0
    assert "WARNING: parent misses" in capfd.readouterr().out
