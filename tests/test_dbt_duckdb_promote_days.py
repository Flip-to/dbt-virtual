"""Real dbt-duckdb: `promote` judges a tracked `interval` table by its days (spec, section 5)."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from tests.test_dbt_duckdb_record_days import CONFIG, YML
from tests.test_dbt_duckdb_regressions import Project

TODAY = date.today()
START = TODAY - timedelta(days=10)
MODEL = (CONFIG % "").replace("2026-01-01", START.isoformat()) + f"select date '{START.isoformat()}' as day\n"


def _build(p: Project, fps: dict, first: int, last: int, release: str, *args: str) -> None:
    """Days `START + first` up to, not including, `START + last`, registered as `release`."""
    dbt_vars = {
        "_dbt_virtual_env": "staging",
        "_dbt_virtual_fps": fps,
        "_dbt_virtual_release": release,
        "from_day": (START + timedelta(days=first)).isoformat(),
        "to_day": (START + timedelta(days=last)).isoformat(),
    }
    p.dbt("build", "--target", "staging", "--vars", json.dumps(dbt_vars), *args)
    p.operation("virtual_seal_release", {"release_id": release}, env="staging")


def _promote(p: Project, release: str) -> int:
    return p.cli("promote", "--from", "staging", "--to", "prod", "--release", release, "--skip-fingerprint-check", "--no-audit")


def test_promote_lists_the_missing_days_and_accepts_the_table_once_it_holds_them(
    tmp_path, capfd: pytest.CaptureFixture
) -> None:
    p = Project(tmp_path, {"events": MODEL}, project_yml=YML)
    fps = p.fingerprints("staging")
    _build(p, fps, 0, 3, "r1")
    capfd.readouterr()
    assert _promote(p, "r1") != 0
    missing = f"events misses {(START + timedelta(days=3)).isoformat()}..{(TODAY - timedelta(days=1)).isoformat()} (7 day(s))"
    assert missing in capfd.readouterr().out
    assert p.query("select count(*) from analytics_physical._environments where environment = 'prod'") == [(0,)]

    # The second window completes the table; its dates in --vars do not make it unpromotable.
    _build(p, fps, 3, 10, "r2")
    assert _promote(p, "r2") == 0
    quality = p.query("select build_quality from analytics_physical._environments where environment = 'prod'")
    assert quality in ([(None,)], [("full",)])  # none counts as full
