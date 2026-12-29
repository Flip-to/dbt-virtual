"""Real dbt-duckdb: `promote --fill` completes the release where it was built, then promotes it (spec, section 5)."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from tests.test_dbt_duckdb_record_days import CONFIG, YML
from tests.test_dbt_duckdb_regressions import Project

TODAY = date.today()
START = TODAY - timedelta(days=10)
ON = YML.replace("    interval_vars:", "    fingerprint_without_interval_vars: true\n    interval_vars:")
HEAD = (CONFIG % "").replace("2026-01-01", START.isoformat())
WINDOW = (
    "where day >= cast('{{ var('from_day', '2000-01-01') }}' as date)\n"
    "  and day < cast('{{ var('to_day', '2100-01-01') }}' as date)\n"
)


def _models(version: str) -> dict[str, str]:
    days = f"select cast(range as date) as day from range(date '{START}', date '{TODAY}', interval 1 day)"
    return {
        "parent": HEAD + f"select day, '{version}' as v from ({days}) as d\n" + WINDOW,
        "child": HEAD + "select day, v as parent_v from {{ ref('parent') }}\n" + WINDOW,
    }


def _window(first: int, last: int) -> str:
    bounds = {"from_day": str(START + timedelta(days=first)), "to_day": str(START + timedelta(days=last))}
    return json.dumps(bounds)


def _promote(p: Project, release: str, *args: str) -> int:
    base = ["promote", "--from", "staging", "--to", "prod", "--release", release, "--no-audit"]
    return p.cli(*base, "--compile-target", "staging", *args)


def _served(p: Project) -> list[tuple]:
    return p.query("select day, parent_v from analytics.child order by 1")


def test_fill_completes_a_changed_parent_and_child_and_then_promotes(tmp_path, capfd: pytest.CaptureFixture) -> None:
    p = Project(tmp_path, _models("old"), project_yml=ON)
    assert p.cli("build", "--env", "staging", "--release", "r1") == 0
    assert _promote(p, "r1") == 0
    old = _served(p)
    assert len(old) == 10

    p.write_models(_models("new"))
    # A changed model is seeded with production's days; `--full-refresh` starts it empty, so 7 days are missing.
    assert p.cli("build", "--env", "staging", "--release", "r2", "--full-refresh", "--vars", _window(0, 3)) == 0
    capfd.readouterr()
    assert _promote(p, "r2") != 0
    assert "misses" in capfd.readouterr().out

    assert _promote(p, "r2", "--fill", "--max-fill-days", "3") != 0
    assert _promote(p, "r2", "--fill", "--dry-run") == 0
    assert "(7 day(s))" in capfd.readouterr().out
    assert _served(p) == old

    assert _promote(p, "r2", "--fill") == 0
    assert _served(p) == [(day, "new") for day, _ in old]


def test_fill_refuses_a_release_of_other_code(tmp_path, capfd: pytest.CaptureFixture) -> None:
    p = Project(tmp_path, _models("old"), project_yml=ON)
    assert p.cli("build", "--env", "staging", "--release", "r1", "--vars", _window(0, 3)) == 0
    p.write_models(_models("new"))
    capfd.readouterr()
    assert _promote(p, "r1", "--fill") != 0
    assert "changed since release 'r1' was built" in capfd.readouterr().err
    assert p.query("select count(*) from analytics_physical._environments where environment = 'prod'") == [(0,)]
