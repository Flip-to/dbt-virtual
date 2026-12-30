"""Real dbt-duckdb: `_intervals` records which days an `interval` table holds (spec, section 2)."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import duckdb
import pytest

from tests.test_dbt_duckdb_regressions import PROJECT_YML, Project

YML = PROJECT_YML.replace(
    "    use_ctas_for_clone: true\n",
    "    use_ctas_for_clone: true\n    interval_vars: {start: from_day, end: to_day}\n",
)
CONFIG = (
    "{{ config(materialized='incremental', incremental_strategy='delete+insert', unique_key='day',\n"
    "    pre_hook=['{{ dbt_virtual.check_run_lease() }}'],\n"
    "    meta={'dbt_virtual': {'interval': {'column': 'day', 'start': '2026-01-01'%s}}}) }}\n"
)
DAYS = (
    "select cast(range as date) as day from range(date '2026-01-01', current_date + 1, interval 1 day)\n"
    "where range >= cast('{{ var('from_day', none) or '2026-01-01' }}' as date)\n"
    "  and range < cast('{{ var('to_day', none) or '9999-01-01' }}' as date)\n"
)
PARENT = CONFIG % "" + DAYS
CHILD = CONFIG % ", 'lookback': 2" + "select * from {{ ref('parent') }}\n" + DAYS.split("\n", 1)[1].replace("where range", "where day").replace("and range", "and day")


def _window(start: str, end: str) -> tuple[str, str]:
    return "--vars", json.dumps({"from_day": f"2026-01-{start}", "to_day": f"2026-01-{end}"})


def _days(p: Project, model: str, env: str = "staging") -> list[tuple[str, str, str]]:
    return [
        (start[-2:], end[-2:], origin)
        for start, end, origin in p.query(
            "select i.start_ts, i.end_ts, i.origin from analytics_physical._intervals i "
            "join analytics_physical._environments e using (physical_identifier) "
            f"where e.environment = '{env}' and e.model_name = '{model}' "
            "and i.origin not in ('tracked') order by i.start_ts"
        )
    ]


def _run(p: Project, fps: dict, start: str = "", end: str = "", env: str = "staging", *args: str, **extra) -> None:
    """A run with fixed fingerprints: one table whatever the window, as PR 7 of the spec will name them."""
    window = {"from_day": f"2026-01-{start}", "to_day": f"2026-01-{end}"} if start else {}
    dbt_vars = {"_dbt_virtual_env": env, "_dbt_virtual_fps": fps, **window, **extra}
    p.dbt("run", "--target", env, "--vars", json.dumps(dbt_vars), *args)


@pytest.fixture
def project(tmp_path):
    def make(models: dict[str, str]) -> Project:
        return Project(tmp_path, models, project_yml=YML)

    return make


def test_days_of_each_window_are_recorded_and_a_full_refresh_starts_over(project) -> None:
    p = project({"parent": PARENT})
    fps = p.fingerprints("staging")
    _run(p, fps, "01", "04")
    assert _days(p, "parent") == [("01", "04", "built")]
    _run(p, fps, "06", "08")
    assert _days(p, "parent") == [("01", "04", "built"), ("06", "08", "built")]
    # Rewriting some days replaces their record.
    _run(p, fps, "03", "07")
    assert _days(p, "parent") == [("01", "03", "built"), ("03", "07", "built"), ("07", "08", "built")]
    _run(p, fps, "09", "10", "staging", "--full-refresh")
    assert _days(p, "parent") == [("09", "10", "built")]


def test_a_child_records_only_days_its_parent_held_with_the_lookback(project) -> None:
    p = project({"parent": PARENT, "child": CHILD})
    fps = p.fingerprints("staging")
    _run(p, fps, "04", "08", "staging", "--select", "parent")
    _run(p, fps, "01", "11", "staging", "--select", "child")
    # Days 4 and 5 look back to days the parent lacks; days before the parent's start need nothing.
    assert _days(p, "child") == [("06", "08", "built")]


def test_a_changed_child_of_a_reused_parent_records_its_days(project) -> None:
    p = project({"parent": PARENT, "child": CHILD})
    _run(p, p.fingerprints("prod"), env="prod")
    today = datetime.now(timezone.utc).strftime("%d")
    p.write_models({"parent": PARENT, "child": CHILD + "  and true\n"})
    fps = p.fingerprints("staging")
    # The first build of the environment: its pointer to the parent is written in this run's on-run-start.
    _run(p, fps, "03", "05", "staging", "--select", "child",
         _dbt_virtual_reuse={"parent": fps["parent"]}, _dbt_virtual_seeded=[])
    assert _days(p, "child") == [("01", "03", "inherited"), ("03", "05", "built"), ("05", today, "inherited")]


def test_a_clone_of_an_untracked_table_inherits_as_far_as_its_rows_go(project) -> None:
    p = project({"parent": PARENT})
    _run(p, p.fingerprints("prod"), "01", "09", env="prod")
    with duckdb.connect(p.db_path) as con:
        con.execute("delete from analytics_physical._intervals")
        con.execute("update analytics_physical._environments set build_quality = 'full'")
    p.write_models({"parent": PARENT + "  and true\n"})
    _run(p, p.fingerprints("staging"), "05", "06")
    assert _days(p, "parent") == [("01", "05", "inherited"), ("05", "06", "built"), ("06", "08", "inherited")]


def test_empty_removes_the_days_it_writes_and_a_failed_run_records_none(project) -> None:
    p = project({"parent": PARENT})
    fps = p.fingerprints("staging")
    _run(p, fps, "01", "06")
    _run(p, fps, "02", "03", "staging", "--empty")
    assert _days(p, "parent") == [("01", "02", "built"), ("03", "06", "built")]
    p.write_models({"parent": PARENT + "  and error('boom') is null\n"})
    with pytest.raises(AssertionError):
        _run(p, fps, "04", "05")
    assert _days(p, "parent") == [("01", "02", "built"), ("03", "04", "built"), ("05", "06", "built")]


def test_a_run_without_a_window_on_a_tracked_table_is_refused(tmp_path, capfd: pytest.CaptureFixture) -> None:
    nodefault = CONFIG % "" + "select date '2026-01-01' as day union all select date '2026-01-03'\n"
    p = Project(tmp_path, {"parent": nodefault}, project_yml=YML)
    assert p.cli("build", "--env", "staging") == 0
    assert _days(p, "parent") == [("01", "03", "built")]  # up to its last day with rows
    capfd.readouterr()
    assert p.cli("build", "--env", "staging") != 0
    assert "no window is set" in capfd.readouterr().out


def test_a_clone_inherits_the_days_of_its_source(project) -> None:
    p = project({"parent": PARENT})
    _run(p, p.fingerprints("prod"), env="prod")
    # A run without a window records every day from `start` that has ended.
    today = datetime.now(timezone.utc).strftime("%d")
    assert _days(p, "parent", "prod") == [("01", today, "built")]
    p.write_models({"parent": PARENT + "  and true\n"})
    _run(p, p.fingerprints("staging"), "05", "07")
    assert _days(p, "parent") == [("01", "05", "inherited"), ("05", "07", "built"), ("07", today, "inherited")]


def test_status_shows_the_days(project, tmp_path) -> None:
    p = project({"parent": PARENT})
    assert p.cli("build", "--env", "staging", *_window("01", "04")) == 0
    assert p.cli("status", "--env", "staging", "--output", str(tmp_path / "s.json")) == 0
    state = json.loads((tmp_path / "s.json").read_text("utf-8"))
    assert state["intervals"] == {"parent": [{"start": "2026-01-01", "end": "2026-01-04", "origin": "built"}]}


def test_window_vars_listed_as_partial_vars_still_record_their_days(tmp_path) -> None:
    yml = YML.replace("    interval_vars:", "    partial_build_vars: [from_day, to_day]\n    interval_vars:")
    p = Project(tmp_path, {"parent": PARENT}, project_yml=yml)
    _run(p, p.fingerprints("staging"), "01", "04")
    assert _days(p, "parent") == [("01", "04", "built")]


def test_window_vars_under_the_project_name_stop_the_model(tmp_path) -> None:
    # dbt shows them to the project's models and not to the package's on-run-start hook.
    name = next(line.split(":")[1].strip().strip("'\"") for line in YML.splitlines() if line.startswith("name:"))
    yml = YML.replace("vars:\n", f"vars:\n  {name}: {{from_day: '2026-01-01', to_day: '2026-01-04'}}\n", 1)
    p = Project(tmp_path, {"parent": PARENT}, project_yml=yml)
    with pytest.raises(AssertionError, match="top level of"):
        _run(p, p.fingerprints("staging"))
    assert p.query("select count(*) from analytics_physical._intervals where origin in ('built', 'pending')") == [(0,)]


def test_a_window_with_times_removes_the_days_it_cuts(project) -> None:
    p = project({"parent": PARENT})
    fps = p.fingerprints("staging")
    _run(p, fps, "01", "08")
    _run(p, fps, from_day="2026-01-03 06:00:00", to_day="2026-01-05 06:00:00")
    assert _days(p, "parent") == [("01", "03", "built"), ("04", "05", "built"), ("06", "08", "built")]
