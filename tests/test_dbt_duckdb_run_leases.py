"""Real dbt-duckdb: one writer per `interval` table (`docs/specs/20261229_interval_tracking.md`, section 2)."""

from __future__ import annotations

import duckdb
import pytest

from tests.test_dbt_duckdb_regressions import Project, make_project  # noqa: F401

CONFIG = """{{ config(materialized='incremental', incremental_strategy='delete+insert', unique_key='day',
    meta={'dbt_virtual': {'interval': {'column': 'day', 'start': '2026-01-01'}}}%s) }}
select date '2026-01-09' as day, 1 as id
"""
CHECK = "{{ dbt_virtual.check_run_lease() }}"


def _model(hooks: list[str]) -> str:
    return CONFIG % f", pre_hook={hooks!r}"


def _execute(p: Project, sql: str) -> None:
    con = duckdb.connect(p.db_path)
    con.execute(sql)
    con.close()


def _leases(p: Project) -> list[tuple]:
    return p.query("select owner from analytics_physical._locks where environment like 'table:%'")


def _hold(p: Project, table: str, owner: str) -> None:
    _execute(p, 
        f"insert into analytics_physical._locks values ('table:{table}', '{owner}', "
        "current_timestamp, current_timestamp + interval 1 hour)"
    )


def _table(p: Project) -> str:
    return p.query("select table_name from information_schema.tables where table_name like 'events__%'")[0][0]


def test_another_environment_or_a_promotion_stops_a_run_before_it_writes(make_project) -> None:  # noqa: F811
    p: Project = make_project({"events": _model([CHECK])})
    assert p.cli("build", "--env", "staging", "--release", "r1") == 0
    assert _leases(p) == []
    table = _table(p)
    _execute(p, f"update analytics_physical.{table} set id = 7")

    for owner in ("run:prod:abc", "promote:prod:someone"):
        _hold(p, table, owner)
        assert p.cli("build", "--env", "staging", "--full-refresh") != 0
        assert p.query(f"select id from analytics_physical.{table}") == [(7,)]
        assert _leases(p) == [(owner,)]
        _execute(p, "delete from analytics_physical._locks")

    # An earlier run of the same environment is taken over at once.
    _hold(p, table, "run:staging:cancelled")
    assert p.cli("build", "--env", "staging", "--full-refresh") == 0
    assert p.query(f"select id from analytics_physical.{table}") == [(1,)]
    assert _leases(p) == []


def test_a_run_that_lost_its_lease_does_not_write(make_project, capfd: pytest.CaptureFixture) -> None:  # noqa: F811
    steal = "update analytics_physical._locks set owner = 'run:staging:newer' where environment like 'table:%'"
    p: Project = make_project({"events": _model([CHECK])})
    assert p.cli("build", "--env", "staging") == 0
    table = _table(p)
    p.write_models({"events": _model([steal, CHECK])})
    capfd.readouterr()
    assert p.cli("build", "--env", "staging") != 0
    assert "lost the lease" in capfd.readouterr().out
    assert p.query("select table_name from information_schema.tables where table_name like 'events__%'") == [(table,)]


def test_promote_is_refused_while_a_run_writes_and_gives_its_lease_back(make_project) -> None:  # noqa: F811
    p: Project = make_project({"events": _model([CHECK])})
    assert p.cli("build", "--env", "staging", "--release", "r1") == 0
    promote = ("promote", "--from", "staging", "--to", "prod", "--release", "r1", "--skip-fingerprint-check")
    _hold(p, _table(p), "run:staging:writing")
    assert p.cli(*promote) != 0
    assert p.query("select count(*) from analytics_physical._environments where environment = 'prod'") == [(0,)]
    _execute(p, "delete from analytics_physical._locks")
    assert p.cli(*promote) == 0
    assert _leases(p) == []


def test_an_interval_model_without_the_check_is_refused(make_project, capfd: pytest.CaptureFixture) -> None:  # noqa: F811
    model = (CONFIG % "").replace("{{ config(", "{{ config(pre_hook=[], ")
    p: Project = make_project({"events": model})
    assert p.cli("build", "--env", "staging") != 0
    assert "have no lease check" in capfd.readouterr().out
