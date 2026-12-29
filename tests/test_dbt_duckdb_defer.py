"""Real dbt-core + dbt-duckdb: `dbt-virtual build` with `--defer`, `--state` and state selectors."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import duckdb
import pytest

from dbt_virtual.cli import main as dbt_virtual_main
from tests.test_dbt_duckdb_regressions import Project, _table_model, make_project  # noqa: F401

UP = _table_model("select 1 as a")
DOWN = _table_model("select a from {{ ref('up') }}")
OTHER = _table_model("select 7 as o")


@pytest.fixture
def deferred(make_project, monkeypatch) -> tuple[Project, str]:  # noqa: F811
    """A plain production (package disabled) with its manifest kept as the comparison state."""
    proj = make_project({"up": UP, "down": DOWN, "other": OTHER})
    monkeypatch.setenv("DBT_PROFILES_DIR", str(proj.dir))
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


def _build_elsewhere(proj: Project, *args: str) -> int:
    """In an environment of its own: building `prod` would replace the plain tables the state names."""
    return _build(proj, "pr_1", "--target", "staging", *args)


def _compiled_down(proj: Project) -> str:
    return next(Path(proj.dir, "target", "compiled").rglob("down.sql")).read_text("utf-8")


def _physical(proj: Project, model: str) -> str:
    return next(name for name, _ in proj.relations("analytics_physical") if name.startswith(f"{model}__"))


def _run_sql(proj: Project, sql: str) -> None:
    con = duckdb.connect(proj.db_path)
    con.execute(sql)
    con.close()


def test_unselected_parent_is_deferred_then_read_from_the_shared_table(deferred) -> None:
    proj, state = deferred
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
    compiled = _compiled_down(proj)
    assert "analytics_staging" in compiled and "up__" not in compiled


def test_the_fingerprint_does_not_depend_on_where_a_deferred_parent_is_read(deferred) -> None:
    """Production's table, a production that uses the package, then no deferral: the same version of `down`."""
    proj, state = deferred
    assert _build(proj, "prod", "--release", "r1") == 0
    shutil.copytree(proj.dir / "target", proj.dir / "virtualstate")
    virtual = str(proj.dir / "virtualstate")
    seen = []
    for defer, read_from in (
        (["--defer", "--state", state], '"analytics"."up"'),
        (["--defer", "--state", virtual], '"analytics_physical"."up__'),
        ([], '"analytics_staging"."up"'),
    ):
        assert dbt_virtual_main(["--project-dir", str(proj.dir), "plan", "--env", "staging", *defer]) == 0
        assert read_from in _compiled_down(proj), _compiled_down(proj)
        fps = json.loads(Path(proj.dir, ".dbt_virtual", "fingerprints.json").read_text("utf-8"))
        seen.append(fps["by_name"]["down"])
    assert len(set(seen)) == 1, seen


def test_state_selector_and_exclude_choose_what_is_built(deferred) -> None:
    proj, state = deferred
    proj.write_models({"up": UP.replace("1 as a", "2 as a"), "other": OTHER.replace("7", "8")})
    args = ["--select", "state:modified.body+", "--exclude", "other", "--defer", "--state", state]
    assert _build(proj, "staging", *args) == 0
    built = {name.split("__")[0] for name, _ in proj.relations("analytics_physical") if not name.startswith("_")}
    assert built == {"up", "down"}


def test_a_model_that_queries_a_deferred_parent_while_compiling_builds(deferred) -> None:
    proj, state = deferred
    proj.write_models(
        {"down": _table_model(
            "{% set up = ref('up') %}"
            "{% set n = run_query('select max(a) from ' ~ up).rows[0][0] if execute else 0 %}select {{ n }} as a"
        )}
    )
    assert _build(proj, "staging", "--select", "down", "--defer", "--state", state) == 0
    assert proj.query("select a from analytics_staging.down") == [(100,)]


def test_a_view_of_an_older_version_is_not_read(deferred) -> None:
    """The branch changed `up`, built it and reverted it: staging's view still shows the reverted version."""
    proj, state = deferred
    proj.write_models({"up": UP.replace("1 as a", "50 as a")})
    assert _build(proj, "staging", "--select", "up") == 0
    proj.write_models({"up": UP})
    defer = ["--select", "down", "--defer", "--state", state]
    assert _build(proj, "staging", *defer) == 0
    assert proj.query("select a from analytics_staging.down") == [(100,)]  # nobody built it: production

    assert _build(proj, "prod", "--select", "up") == 0
    proj.write_models({"down": DOWN.replace("select a ", "select a + 1 as a ")})
    assert _build(proj, "staging", *defer) == 0
    assert proj.query("select a from analytics_staging.down") == [(2,)]


@pytest.mark.parametrize("unfinished", ["unregistered", "partial"])
def test_an_unfinished_shared_table_is_not_read(deferred, unfinished: str, capfd) -> None:
    proj, state = deferred
    assert _build_elsewhere(proj, "--select", "up") == 0
    if unfinished == "partial":
        _run_sql(proj, "update analytics_physical._environments set build_quality = 'partial'")
        _run_sql(proj, "update analytics_physical._releases set build_quality = 'partial'")
    else:
        _run_sql(proj, "delete from analytics_physical._environments")
        _run_sql(proj, "delete from analytics_physical._releases")
    assert _build(proj, "staging", "--select", "down", "--defer", "--state", state) == 0
    assert proj.query("select a from analytics_staging.down") == [(100,)]

    # A new model is not in the state: there is nothing else to read.
    proj.write_models({"up": UP, "new_up": UP, "down": DOWN.replace("'up'", "'new_up'")})
    assert _build_elsewhere(proj, "--select", "new_up") == 0
    _run_sql(proj, "delete from analytics_physical._environments")
    _run_sql(proj, "delete from analytics_physical._releases")
    capfd.readouterr()
    assert _build(proj, "staging", "--select", "down", "--defer", "--state", state) != 0
    assert "cannot defer ref('new_up')" in capfd.readouterr().out


def test_defer_to_a_production_that_uses_the_package(deferred) -> None:
    """The state names `up__<fp>`: a model that queries it while compiling finds it, before any view exists."""
    proj, _ = deferred
    assert _build(proj, "prod", "--release", "r1") == 0
    shutil.copytree(proj.dir / "target", proj.dir / "virtualstate")
    _run_sql(proj, "update analytics_physical." + _physical(proj, "up") + " set a = 7")
    proj.write_models(
        {"up": UP.replace("1 as a", "2 as a"),  # changed, not selected, built by nobody
         "down": _table_model(
            "{% set up = ref('up') %}"
            "{% set n = run_query('select max(a) from ' ~ up).rows[0][0] if execute else 0 %}select {{ n }} as a"
        )}
    )  # fmt: skip
    assert _build(proj, "staging", "--select", "down", "--defer", "--state", str(proj.dir / "virtualstate")) == 0
    assert proj.query("select a from analytics_staging.down") == [(7,)]


def test_exclude_leaves_out_tests_too(deferred) -> None:
    proj, _ = deferred
    (proj.dir / "models" / "schema.yml").write_text(
        "models:\n  - name: other\n    columns:\n      - name: o\n        data_tests:\n"
        "          - accepted_values:\n              name: always_fails\n              arguments: {values: [0]}\n",
        encoding="utf-8",
    )
    assert _build(proj, "staging", "--select", "other") != 0
    proj.write_models({"other": OTHER.replace("7", "8")})
    assert _build(proj, "staging", "--select", "other", "--exclude", "always_fails") == 0


def test_a_promoted_view_reads_the_target_environments_parent(deferred) -> None:
    """Staging's view reads the table another environment built; production's must read production's `up`."""
    proj, state = deferred
    assert _build(proj, "prod", "--select", "up", "--release", "r1") == 0
    _run_sql(proj, "update analytics_physical." + _physical(proj, "up") + " set a = 7")
    view = "{{ config(materialized='view') }}select a from {{ ref('up') }}"
    proj.write_models({"up": UP.replace("1 as a", "2 as a"), "v": view})
    assert _build_elsewhere(proj, "--select", "up") == 0
    defer = ["--select", "v", "--defer", "--state", state, "--release", "r2"]
    assert _build(proj, "staging", *defer) == 0
    assert proj.query("select a from analytics_staging.v") == [(2,)]
    promote = ["promote", "--from", "staging", "--to", "prod", "--release", "r2", "--skip-fingerprint-check"]
    assert dbt_virtual_main(["--project-dir", str(proj.dir), *promote]) == 0
    assert proj.query("select a from analytics.v") == [(7,)]
