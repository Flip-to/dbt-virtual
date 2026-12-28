"""Real dbt-core + dbt-duckdb: `dbt-virtual build` with `--defer`, `--state` and state selectors."""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from dbt_virtual.cli import main as dbt_virtual_main
from tests.test_dbt_duckdb_regressions import Project, _table_model, make_project  # noqa: F401

UP = _table_model("select 1 as a")
DOWN = _table_model("select a from {{ ref('up') }}")
OTHER = _table_model("select 7 as o")


@pytest.fixture
def deferred(make_project) -> tuple[Project, str]:  # noqa: F811
    """A plain production (package disabled) with its manifest kept as the comparison state."""
    proj = make_project({"up": UP, "down": DOWN, "other": OTHER})
    proj.dbt(
        "run", "--target", "prod", "--target-path", "prodstate",
        "--vars", json.dumps({"dbt_virtual": {"enabled": False}}),
    )  # fmt: skip
    con = duckdb.connect(proj.db_path)
    con.execute("update analytics.up set a = 100")  # tells production's table from one built here
    con.close()
    return proj, str(Path(proj.dir) / "prodstate")


def _build(proj: Project, env: str, *args: str) -> int:
    return dbt_virtual_main(["--project-dir", str(proj.dir), "build", "--env", env, *args])


def test_unselected_parent_is_deferred_then_read_from_the_shared_table(deferred, monkeypatch) -> None:
    proj, state = deferred
    monkeypatch.setenv("DBT_PROFILES_DIR", str(proj.dir))
    # Nobody built `up`: dbt defers to production.
    assert _build(proj, "staging", "--select", "down", "--defer", "--state", state) == 0
    assert proj.query("select a from analytics_staging.down") == [(100,)]
    assert "up" not in dict(proj.relations("analytics_staging"))

    # Another environment built `up`, so dbt no longer defers it. This environment has no view of it.
    assert _build(proj, "prod", "--select", "up") == 0
    proj.write_models({"down": DOWN.replace("select a ", "select a + 1 as a ")})
    assert _build(proj, "staging", "--select", "down", "--defer", "--state", state) == 0
    assert proj.query("select a from analytics_staging.down") == [(2,)]

    # Once this environment has its own view, the view is what `ref()` reads.
    assert _build(proj, "staging", "--select", "up") == 0
    proj.write_models({"down": DOWN.replace("select a ", "select a + 2 as a ")})
    assert _build(proj, "staging", "--select", "down", "--defer", "--state", state) == 0
    compiled = next(Path(proj.dir, "target", "compiled").rglob("down.sql")).read_text("utf-8")
    assert "analytics_staging" in compiled and "up__" not in compiled


def test_the_fingerprint_does_not_depend_on_where_a_deferred_parent_is_read(deferred, monkeypatch) -> None:
    """Production's table, the shared table, then this environment's view: always the same version of `down`."""
    proj, state = deferred
    monkeypatch.setenv("DBT_PROFILES_DIR", str(proj.dir))
    seen = []
    for build_up_in in (None, "prod", "staging"):
        if build_up_in:
            assert _build(proj, build_up_in, "--select", "up") == 0
        plan = ["plan", "--env", "staging", "--defer", "--state", state]
        assert dbt_virtual_main(["--project-dir", str(proj.dir), *plan]) == 0
        fps = json.loads(Path(proj.dir, ".dbt_virtual", "fingerprints.json").read_text("utf-8"))
        seen.append(fps["by_name"]["down"])
    assert len(set(seen)) == 1, seen


def test_state_selector_and_exclude_choose_what_is_built(deferred, monkeypatch) -> None:
    proj, state = deferred
    monkeypatch.setenv("DBT_PROFILES_DIR", str(proj.dir))
    proj.write_models({"up": UP.replace("1 as a", "2 as a"), "other": OTHER.replace("7", "8")})
    args = ["--select", "state:modified.body+", "--exclude", "other", "--defer", "--state", state]
    assert _build(proj, "staging", *args) == 0
    built = {name.split("__")[0] for name, _ in proj.relations("analytics_physical") if not name.startswith("_")}
    assert built == {"up", "down"}


def test_a_model_that_queries_a_deferred_parent_while_compiling_builds(deferred, monkeypatch) -> None:
    proj, state = deferred
    monkeypatch.setenv("DBT_PROFILES_DIR", str(proj.dir))
    proj.write_models(
        {"down": _table_model(
            "{% set up = ref('up') %}"
            "{% set n = run_query('select max(a) from ' ~ up).rows[0][0] if execute else 0 %}select {{ n }} as a"
        )}
    )
    assert _build(proj, "staging", "--select", "down", "--defer", "--state", state) == 0
    assert proj.query("select a from analytics_staging.down") == [(100,)]
