"""Real dbt-duckdb: with `fingerprint_without_interval_vars` the window does not change an `interval` table's name
(spec, section 4)."""

from __future__ import annotations

import json

import pytest

from tests.test_dbt_duckdb_record_days import CONFIG, YML
from tests.test_dbt_duckdb_regressions import Project

ON = YML.replace(
    "    interval_vars:",
    "    fingerprint_without_interval_vars: true\n    partial_build_vars: [from_day, to_day]\n    interval_vars:",
)
# The window is read inside `is_incremental()`, which is false before the table exists and true after.
MODEL = (CONFIG % "") + """select cast(range as date) as day from range(date '2026-01-01', date '2026-01-11', interval 1 day)
where true
{% if is_incremental() or var('from_day', none) %}
  and range >= cast('{{ var('from_day', '2026-01-01') }}' as date) and range < cast('{{ var('to_day', '2026-01-11') }}' as date)
{% endif %}
"""


def _window(start: int, end: int) -> str:
    return json.dumps({"from_day": f"2026-01-{start:02}", "to_day": f"2026-01-{end:02}"})


def _fingerprints(p: Project, window: str) -> dict[str, str]:
    assert p.cli("plan", "--env", "pr_1", "--target", "staging", "--vars", window) == 0
    return json.loads((p.dir / ".dbt_virtual" / "fingerprints.json").read_text("utf-8"))["by_name"]


def test_two_windows_give_one_fingerprint_and_two_pr_environments_fill_one_table(tmp_path) -> None:
    p = Project(tmp_path, {"events": MODEL}, project_yml=ON)
    first = _fingerprints(p, _window(1, 4))
    assert _fingerprints(p, _window(3, 6)) == first

    assert p.cli("build", "--env", "pr_1", "--target", "staging", "--vars", _window(1, 4)) == 0
    # The same code after the first build: the fixed dates still give the same SQL.
    assert _fingerprints(p, _window(3, 6)) == first
    assert p.cli("build", "--env", "pr_2", "--target", "staging", "--vars", _window(3, 6)) == 0
    tables = [name for name, _ in p.relations("analytics_physical") if name.startswith("events__")]
    assert tables == [f"events__{first['events']}"]
    days = p.query(f"select day(day) from analytics_physical.{tables[0]} order by 1")
    assert days == [(d,) for d in range(1, 6)]

    # `promote` computes the same names, so its fingerprint check accepts a release built over a window.
    everything = json.dumps({"from_day": "2026-01-01", "to_day": "2026-12-31"})
    assert p.cli("build", "--env", "staging", "--release", "r1", "--vars", everything) == 0
    assert p.cli("promote", "--from", "staging", "--to", "prod", "--release", "r1", "--compile-target", "staging", "--no-audit") == 0


def test_a_model_below_one_that_renders_the_window_keeps_a_table_per_window(tmp_path) -> None:
    models = {
        "days": "{{ config(materialized='table') }}\nselect cast('{{ var('from_day', '2026-01-01') }}' as date) as day\n",
        "events": (CONFIG % "") + "select day from {{ ref('days') }}\n",
    }
    p = Project(tmp_path, models, project_yml=ON)
    first, second = _fingerprints(p, _window(1, 4)), _fingerprints(p, _window(3, 6))
    assert first["events"] != second["events"]


def test_without_the_switch_each_window_is_its_own_table(tmp_path) -> None:
    p = Project(tmp_path, {"events": MODEL}, project_yml=ON.replace("    fingerprint_without_interval_vars: true\n", ""))
    assert _fingerprints(p, _window(1, 4)) != _fingerprints(p, _window(3, 6))


def test_the_switch_needs_interval_vars(tmp_path, capfd: pytest.CaptureFixture) -> None:
    p = Project(tmp_path, {"events": MODEL}, project_yml=ON.replace("    interval_vars: {start: from_day, end: to_day}\n", ""))
    with pytest.raises(SystemExit, match="needs vars.dbt_virtual.interval_vars"):
        p.cli("plan", "--env", "pr_1", "--target", "staging")
