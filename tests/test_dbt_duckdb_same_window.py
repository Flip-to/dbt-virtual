"""PR environments built over the same date window share their tables, which still never reach production.

DECISION(reuse_partial_tables_of_the_same_window), through real dbt-core + dbt-duckdb.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import duckdb
import pytest

from dbt_virtual.cli import _build_window
from tests.test_dbt_duckdb_promote_guards import _project

WINDOW = ("--vars", "{backfill_start: 2026-11-02}")
QUALITY = "SELECT DISTINCT build_quality FROM analytics_physical._environments WHERE environment = "


def _build(proj, env: str, *args: str) -> None:
    state = str(proj.dir / "state.json")
    assert proj.cli("status", "--env", env, "--output", state, "--target", "staging") == 0
    assert proj.cli("build", "--env", env, "--target", "staging", "--state-file", state, *args) == 0


def _table_of(proj, env: str) -> str:
    return proj.query(
        f"SELECT physical_identifier FROM analytics_physical._environments WHERE environment = '{env}' AND model_name = 'daily'"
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


def test_pointers_keep_the_quality_of_their_table(tmp_path: Path) -> None:
    proj = _project(tmp_path)
    fps = proj.build("staging", "")
    _build(proj, "pr_2", *WINDOW, "--release", "r1")
    assert proj.query(QUALITY + "'pr_2'") == [("partial",)]
    proj.operation("virtual_sync_reused_views", {"env": "pr_2", "models_json": fps})
    assert proj.query(QUALITY + "'pr_2'") == [("full",)]
    proj.operation("virtual_rollback", {"env": "pr_2", "to_release": "r1"})
    assert proj.query(QUALITY + "'pr_2'") == [("partial",)]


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
