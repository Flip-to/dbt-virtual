"""PR environments built over the same date window share their tables, which still never reach production.

DECISION(reuse_partial_tables_of_the_same_window), through real dbt-core + dbt-duckdb.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import duckdb
import pytest

from dbt_virtual.cli import _build_window, _built_from_other_data, _rename_nodes, _window_key
from dbt_virtual.fingerprint import NodeFingerprint, renamed
from tests.test_dbt_duckdb_promote_guards import _project
from tests.test_macros_execution import MacroTestHarness

WINDOW = ("--vars", "{backfill_start: 2026-11-02}")
QUALITY = "SELECT DISTINCT build_quality FROM analytics_physical._environments WHERE environment = "


def _build(proj, env: str, *args: str) -> None:
    state = str(proj.dir / "state.json")
    assert proj.cli("status", "--env", env, "--output", state, "--target", "staging") == 0
    assert proj.cli("build", "--env", env, "--target", "staging", "--state-file", state, *args) == 0


def _table_of(proj, env: str, model: str = "daily") -> str:
    return proj.query(
        f"SELECT physical_identifier FROM analytics_physical._environments WHERE environment = '{env}' AND model_name = '{model}'"
    )[0][0]


def _mark(proj, table: str) -> None:
    """Add a row that is gone once dbt rebuilds the table."""
    con = duckdb.connect(proj.db_path)
    con.execute(f"INSERT INTO {table} VALUES (-1)")
    con.close()


def _marked(proj, table: str) -> bool:
    return proj.query(f"SELECT count(*) FROM {table} WHERE n = -1") == [(1,)]


def test_two_pull_requests_with_the_same_window_share_tables(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proj = _project(tmp_path)
    _build(proj, "pr_1", *WINDOW, "--release", "r1")
    table = _table_of(proj, "pr_1")
    _mark(proj, table)

    # Builds of the same code that hold other data never write to that table.
    monkeypatch.setenv("DBT_EMPTY", "true")
    _build(proj, "pr_empty", *WINDOW)
    monkeypatch.delenv("DBT_EMPTY")
    _build(proj, "pr_other", "--vars", "{backfill_start: 2026-11-03}")
    _build(proj, "staging", *WINDOW)
    assert table not in {_table_of(proj, env) for env in ("pr_empty", "pr_other", "staging")}

    _build(proj, "pr_2", *WINDOW, "--release", "r2")
    assert _table_of(proj, "pr_2") == table
    assert _marked(proj, table)  # reused, not rebuilt
    assert proj.query(QUALITY + "'pr_2'") == [("partial",)]

    # The reused tables are as partial in `pr_2` as in `pr_1`: its release is refused.
    refused = proj.operation(
        "virtual_promote", {"from_env": "pr_2", "to_env": "prod", "release_id": "r2"}, expect_ok=False
    )
    assert refused.returncode != 0 and "built partially" in refused.stdout, refused.stdout
    assert proj.relations("analytics") == []


def test_a_window_never_overwrites_a_full_table(tmp_path: Path) -> None:
    proj = _project(tmp_path)
    _build(proj, "pr_1")
    table = _table_of(proj, "pr_1")
    _mark(proj, table)

    run = ("run", "--env", "pr_1", "--target", "staging", *WINDOW)
    assert proj.cli(*run) == 2
    assert proj.cli(*run, "--allow-changes") == 0
    assert _table_of(proj, "pr_1") != table
    assert _marked(proj, table)


def test_a_table_built_from_another_windows_parent_is_not_shared(tmp_path: Path) -> None:
    proj = _project(tmp_path)
    other = ("--vars", "{backfill_start: 2026-11-03}")
    _build(proj, "pr_1", *WINDOW)
    _build(proj, "pr_1", *other, "--select", "daily")  # reads `events` of the first window: 2 rows, not 1
    mixed = _table_of(proj, "pr_1")
    assert proj.query(f"SELECT n FROM {mixed}") == [(2,)]
    # `dbt-virtual dbt --defer` still finds the environment's tables of its window.
    state = tmp_path / "state"
    proj.dbt("parse", "--target", "prod", "--target-path", str(state))
    show = ("show", "--quiet", "--output", "json", "--target", "staging", "--defer", "--state", str(state))
    assert proj.cli("dbt", "--env", "pr_1", *show, "--inline", "select n from {{ ref('daily') }}", *other) == 0

    _build(proj, "pr_2", *other)
    assert proj.query(f"SELECT n FROM {_table_of(proj, 'pr_2')}") == [(1,)]
    _build(proj, "pr_1", *other)
    assert _table_of(proj, "pr_1") == _table_of(proj, "pr_2") != mixed


def test_run_does_not_share_a_table_it_built_through_an_old_view(tmp_path: Path) -> None:
    """`run` builds tables only: a changed view between two of them still shows its old version."""
    proj = _project(tmp_path)
    view = "{{ config(materialized='view') }}\nselect * from {{ ref('events') }}"
    proj.write_models({"recent": view, "daily": DAILY_OVER_RECENT})
    _build(proj, "pr_1", *WINDOW)
    proj.write_models({"recent": view + " where id > 2"})
    assert proj.cli("run", "--env", "pr_1", "--target", "staging", *WINDOW, "--allow-changes") == 0
    assert proj.query(f"SELECT n FROM {_table_of(proj, 'pr_1')}") == [(2,)]

    _build(proj, "pr_2", *WINDOW)
    assert proj.query(f"SELECT n FROM {_table_of(proj, 'pr_2')}") == [(1,)]


DAILY_OVER_RECENT = "{{ config(materialized='table') }}\nselect count(*) as n from {{ ref('recent') }}\n"


def test_a_view_deferred_past_its_parent_is_deployed_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The view alone reads the complete table of prod; the table below it must not take that as its window."""
    proj = _project(tmp_path)
    view = "{{ config(materialized='view') }}\nselect * from {{ ref('events') }}"
    proj.write_models({"recent": view, "daily": DAILY_OVER_RECENT})
    monkeypatch.setenv("DBT_PROFILES_DIR", str(proj.dir))
    state = tmp_path / "state"  # a production without the package
    plain = json.dumps({"dbt_virtual": {"enabled": False}})
    proj.dbt("run", "--target", "prod", "--target-path", str(state), "--vars", plain)
    _build(proj, "pr_1", *WINDOW, "--select", "recent", "--defer", "--state", str(state))
    assert proj.query("SELECT count(*) FROM analytics_pr_1.recent") == [(3,)]

    _build(proj, "pr_1", *WINDOW)
    _build(proj, "pr_2", *WINDOW)
    assert proj.query(f"SELECT n FROM {_table_of(proj, 'pr_2')}") == [(2,)]


def test_a_table_below_a_plain_dbt_model_is_not_shared(tmp_path: Path) -> None:
    """`build` does not build plain models, so what they hold is known to nobody."""
    proj = _project(tmp_path)
    plain = "{{ config(materialized='view', virtual_env=false) }}\nselect * from {{ ref('events') }}"
    proj.write_models({"recent": plain, "daily": DAILY_OVER_RECENT})
    show = ("--env", "pr_1", "run", "--target", "staging", "--select", "recent")
    _build(proj, "pr_1", *WINDOW, "--select", "events")
    assert proj.cli("dbt", *show, *WINDOW) == 0
    _build(proj, "pr_1", *WINDOW)
    _build(proj, "pr_2", *WINDOW)
    assert _table_of(proj, "pr_1", "events") == _table_of(proj, "pr_2", "events")
    assert _table_of(proj, "pr_1") != _table_of(proj, "pr_2")


def test_pointers_keep_the_quality_of_their_table(tmp_path: Path) -> None:
    proj = _project(tmp_path)
    fps = proj.build("staging", "r_full")
    _build(proj, "pr_2", *WINDOW, "--release", "r1")
    assert proj.query(QUALITY + "'pr_2'") == [("partial",)]
    sync = {"env": "pr_2", "models_json": fps}
    proj.operation("virtual_sync_reused_views", sync)
    assert proj.query(QUALITY + "'pr_2'") == [("full",)]
    proj.operation("virtual_rollback", {"env": "pr_2", "to_release": "r1"})
    assert proj.query(QUALITY + "'pr_2'") == [("partial",)]

    # The release says `full`, but a partial run overwrote its tables since.
    con = duckdb.connect(proj.db_path)
    con.execute("UPDATE analytics_physical._environments SET build_quality = 'partial', updated_at = now() WHERE environment = 'staging'")
    con.close()
    proj.operation("virtual_rollback", {"env": "staging", "to_release": "r_full"})
    assert proj.query(QUALITY + "'staging'") == [("partial",)]

    # Nothing vouches for a table that is not registered any more.
    con = duckdb.connect(proj.db_path)
    con.execute("DELETE FROM analytics_physical._environments")
    con.execute("DELETE FROM analytics_physical._releases")
    con.close()
    proj.operation("virtual_sync_reused_views", sync)
    assert proj.query(QUALITY + "'pr_2'") == [("partial",)]


def _fp(name: str, materialized: str) -> NodeFingerprint:
    return NodeFingerprint(f"model.p.{name}", name, "model", materialized, "0123456789ab", name if materialized == "view" else f"{name}__0123456789ab")


def test_a_view_is_deployed_again_when_a_table_below_it_is_renamed() -> None:
    parents = {"v": ["t"], "w": ["v"], "alone": []}
    manifest = {"nodes": {f"model.p.{n}": {"depends_on": {"nodes": [f"model.p.{p}" for p in ps]}} for n, ps in parents.items()}}
    fps = {f"model.p.{n}": _fp(n, "table" if n == "t" else "view") for n in ("t", "v", "w", "alone")}
    first = _rename_nodes(manifest, fps, {"model.p.t": ("a",)})
    second = _rename_nodes(manifest, fps, {"model.p.t": ("b",)})
    moved = {fp.name for uid, fp in first.items() if fp.fingerprint != second[uid].fingerprint}
    assert moved == {"t", "v", "w"}
    assert first["model.p.v"].physical_identifier == "v"
    assert _rename_nodes(manifest, fps, {}) == fps


def test_an_ephemeral_parent_is_not_a_parent_that_was_left_out() -> None:
    """It is never registered, so it always looks out of date, but its SQL is inlined."""
    parents = {"t": ["e"], "e": ["up"], "up": []}
    manifest = {"nodes": {f"model.p.{n}": {"depends_on": {"nodes": [f"model.p.{p}" for p in ps]}} for n, ps in parents.items()}}
    fps = {f"model.p.{n}": _fp(n, "ephemeral" if n == "e" else "table") for n in parents}
    assert _built_from_other_data(manifest, fps, {"model.p.t"}, {"model.p.e", "model.p.t"}) == set()
    assert _built_from_other_data(manifest, fps, {"model.p.t"}, set(fps)) == {"model.p.t"}


def test_the_macro_names_window_tables_like_the_cli() -> None:
    key, plain = _window_key({"since": "2026-11-02"}), _fp("t", "table")
    harness = MacroTestHarness(
        vars_dict={"_dbt_virtual_window": key, "_dbt_virtual_env": "pr_1", "_dbt_virtual_fps": {"t": plain.fingerprint}}
    )
    names = harness.call_macro("window_table_names", "t")
    assert names[:2] == [renamed(plain, *keys).physical_identifier for keys in ((key,), (key, "pr_1"))]
    assert names[2] == renamed(plain, "pr_1").physical_identifier
    del harness.vars_dict["_dbt_virtual_window"]
    assert harness.call_macro("window_table_names", "t") == []


def test_the_window_of_a_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DBT_EMPTY", raising=False)
    monkeypatch.delenv("DBT_ENGINE_EMPTY", raising=False)

    def window(env: str = "pr_1", project_vars: str = "", start: str | None = None, **user_vars: object):
        (tmp_path / "dbt_project.yml").write_text(
            f"vars:\n{project_vars}  dbt_virtual:\n    partial_build_vars: [since, until]\n"
            "    env_schemas: {staging: s}\n",
            encoding="utf-8",
        )
        ns = argparse.Namespace(env=env, vars=json.dumps(user_vars), start=start)
        return _build_window(ns, tmp_path)

    assert window(since="2026-11-02") == {"since": "2026-11-02"}
    assert window(since="a", start="b") == {"since": "a", "_dbt_virtual_start": "b"}
    assert window() is None
    assert window(start="b") is None
    assert window(since="a", _dbt_virtual_partial=True) is None
    assert window(since="a", project_vars="  until: x\n") is None
    assert window(since="a", until="b", project_vars="  until: x\n") == {"since": "a", "until": "b"}
    assert window(env="staging", since="a") is None
    assert window(env="prod", since="a") is None
    monkeypatch.setenv("DBT_EMPTY", "true")
    assert window(since="a") is None
