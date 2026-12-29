"""PR environments built over the same date window share their tables, which still never reach production.

DECISION(reuse_partial_tables_of_the_same_window), through real dbt-core + dbt-duckdb.
"""

from __future__ import annotations

import json
from pathlib import Path

import duckdb

from tests.test_dbt_duckdb_promote_guards import _project

WINDOW = ("--vars", "{backfill_start: 2026-11-02}")


def test_two_pull_requests_with_the_same_window_share_tables(tmp_path: Path) -> None:
    proj = _project(tmp_path)
    state = proj.dir / "state.json"

    def build(env: str, *args: str) -> None:
        assert proj.cli("status", "--env", env, "--output", str(state), "--target", "staging") == 0
        assert proj.cli("build", "--env", env, "--target", "staging", "--state-file", str(state), *args) == 0

    def marked() -> int:
        """Rows only this test inserted: they are gone once dbt rebuilds the table."""
        return sum(proj.query(f"SELECT count(*) FROM analytics_physical.{t} WHERE n = -1")[0][0] for t in tables)

    build("pr_1", *WINDOW, "--release", "r1")
    tables = [n for n, _ in proj.relations("analytics_physical") if n.startswith("daily__")]
    assert len(tables) == 1
    con = duckdb.connect(proj.db_path)
    con.execute(f"INSERT INTO analytics_physical.{tables[0]} VALUES (-1)")
    con.close()

    build("pr_2", *WINDOW, "--release", "r2")
    assert marked() == 1  # reused, not rebuilt
    rows = proj.query("SELECT DISTINCT build_quality, build_window FROM analytics_physical._environments")
    assert rows == [("partial", '{"backfill_start": "2026-11-02"}')]

    # The reused tables are as partial in `pr_2` as in `pr_1`: its release is refused.
    refused = proj.operation(
        "virtual_promote", {"from_env": "pr_2", "to_env": "prod", "release_id": "r2"}, expect_ok=False
    )
    assert refused.returncode != 0 and "built partially" in refused.stdout, refused.stdout
    assert proj.relations("analytics") == []

    # A listed environment builds its own.
    build("staging", *WINDOW)
    assert marked() == 0


def test_a_window_is_withdrawn_before_its_table_is_overwritten(tmp_path: Path) -> None:
    """An `--empty` run of the same code stops before it registers anything (here: a failing post-hook)."""
    proj = _project(tmp_path)
    state = proj.dir / "state.json"
    build = ("build", "--target", "staging", *WINDOW)
    status = ("status", "--env", "pr_3", "--output", str(state), "--target", "staging")
    assert proj.cli(*build, "--env", "pr_1", "--release", "r1") == 0
    assert proj.cli(*status) == 0  # read before the other run starts

    fps = json.loads((proj.dir / ".dbt_virtual" / "fingerprints.json").read_text("utf-8"))["by_name"]
    dbt_vars = {"backfill_start": "2026-11-02", "_dbt_virtual_fps": fps, "_dbt_virtual_env": "pr_2"}
    project_yml = proj.dir / "dbt_project.yml"
    text = project_yml.read_text("utf-8")
    broken = text.replace('"{{ dbt_virtual.sync_env_view() }}"', "\"select error('stopped')\"")
    assert broken != text
    project_yml.write_text(broken, encoding="utf-8")
    proj.dbt("run", "--empty", "--target", "staging", "--vars", json.dumps(dbt_vars), expect_ok=False)
    project_yml.write_text(text, encoding="utf-8")
    for registry in ("_environments", "_releases"):
        rows = proj.query(f"SELECT DISTINCT build_quality, build_window FROM analytics_physical.{registry}")
        assert rows == [("partial", None)], registry

    (table,) = [n for n, _ in proj.relations("analytics_physical") if n.startswith("daily__")]
    con = duckdb.connect(proj.db_path)
    con.execute(f"INSERT INTO analytics_physical.{table} VALUES (-1)")
    con.close()

    # A plan made from the older state is stopped before a view moves; a new one rebuilds.
    assert proj.cli(*build, "--env", "pr_3", "--state-file", str(state)) != 0
    assert not proj.query("SELECT 1 FROM analytics_physical._environments WHERE environment = 'pr_3'")
    assert proj.cli(*status) == 0
    assert proj.cli(*build, "--env", "pr_3", "--state-file", str(state)) == 0
    assert proj.query(f"SELECT count(*) FROM analytics_physical.{table} WHERE n = -1") == [(0,)]


def test_a_pointer_that_moves_to_a_full_table_is_full_again(tmp_path: Path) -> None:
    proj = _project(tmp_path)
    fps = proj.build("staging", "")
    quality = "SELECT DISTINCT build_quality, build_window FROM analytics_physical._environments WHERE environment = 'pr_2'"
    assert proj.cli("build", "--env", "pr_2", "--target", "staging", *WINDOW) == 0
    assert proj.query(quality) == [("partial", '{"backfill_start": "2026-11-02"}')]
    proj.operation("virtual_sync_reused_views", {"env": "pr_2", "models_json": fps})
    assert proj.query(quality) == [("full", None)]
