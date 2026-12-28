"""Real dbt-core + dbt-duckdb: a build never drops a table another live build is creating
(`macros/lifecycle/build_leases.sql`, `docs/decisions/20261228_build_leases_per_physical_table.md`)."""

from __future__ import annotations

import json

import duckdb

from dbt_virtual import cli
from tests.test_dbt_duckdb_regressions import INCREMENTAL_V1, INCREMENTAL_V2, Project, make_project  # noqa: F401


def _build(proj: Project, env: str, fps: dict[str, str]):
    dbt_vars = json.dumps({"_dbt_virtual_fps": fps, "_dbt_virtual_env": env})
    return proj.dbt("build", "--target", env, "--vars", dbt_vars, expect_ok=False)


def _write(proj: Project, *statements: str) -> None:
    con = duckdb.connect(proj.db_path)
    try:
        for sql in statements:
            con.execute(sql)
    finally:
        con.close()


def test_a_table_of_a_live_build_is_kept_and_a_leftover_is_rebuilt(make_project) -> None:  # noqa: F811
    proj = make_project({"events": INCREMENTAL_V1})
    fps = proj.build("prod", "")
    table = f"analytics_physical.events__{fps['events']}"
    assert proj.query("SELECT * FROM analytics_physical._locks") == []  # a finished build keeps no lease

    # Another environment is still building the same table: it exists, is not registered, and is leased.
    _write(
        proj,
        "DELETE FROM analytics_physical._environments",
        "DELETE FROM analytics_physical._releases",
        f"DELETE FROM {table} WHERE id = 1",
        f"INSERT INTO analytics_physical._locks VALUES ('table:events__{fps['events']}', 'env:pr_a', "
        "now()::timestamp, now()::timestamp + INTERVAL 1 DAY)",
    )
    kept = proj.query(f"SELECT id FROM {table} ORDER BY id")
    blocked = _build(proj, "staging", fps)
    assert blocked.returncode != 0
    assert "another build is creating the same physical table" in blocked.stdout and "env:pr_a" in blocked.stdout
    assert proj.query(f"SELECT id FROM {table} ORDER BY id") == kept
    assert proj.query("SELECT owner FROM analytics_physical._locks") == [("env:pr_a",)]

    # That build was killed and its lease ran out: the table is a leftover again and is rebuilt.
    _write(proj, "UPDATE analytics_physical._locks SET expires_at = now()::timestamp - INTERVAL 1 DAY")
    done = _build(proj, "staging", fps)
    assert done.returncode == 0, done.stdout
    assert "never registered" in done.stdout
    assert proj.query(f"SELECT min(id) FROM {table}") == [(1,)]
    assert proj.query("SELECT * FROM analytics_physical._locks") == []


def test_the_cli_releases_the_lease_of_a_build_that_failed_in_on_run_start(make_project, monkeypatch) -> None:  # noqa: F811
    """Real dbt exits with 2 and skips on-run-end when a macro raises there, as a failed CLONE does."""
    proj = make_project({"events": INCREMENTAL_V1})
    project_file = proj.dir / "dbt_project.yml"
    text = project_file.read_text("utf-8")
    hook = '  - "{{ dbt_virtual.seed_incremental_clones() }}"\n'
    assert hook in text
    project_file.write_text(text.replace(hook, hook + '  - "{% if execute and flags.WHICH == \'build\' %}{{ exceptions.raise_compiler_error(\'stop\') }}{% endif %}"\n'), "utf-8")
    monkeypatch.setenv("DBT_PROFILES_DIR", str(proj.dir))
    released = []
    real = cli._release_build_leases

    def spy(*args, **kwargs) -> None:
        released.append(proj.query("SELECT environment FROM analytics_physical._locks"))
        real(*args, **kwargs)

    monkeypatch.setattr(cli, "_release_build_leases", spy)
    assert cli.main(["--project-dir", str(proj.dir), "build", "--env", "staging"]) == 2
    assert len(released) == 1 and released[0][0][0].startswith("table:events__")
    assert proj.query("SELECT * FROM analytics_physical._locks") == []


def test_dbt_retry_leases_and_seeds_again(make_project, monkeypatch) -> None:  # noqa: F811
    """The model fails on data, not on its SQL, so the retry can pass under the same fingerprint."""
    gate = " where (select case when max(stop) = 1 then error('stop now') else true end from analytics.gate)"
    proj = make_project({"events": INCREMENTAL_V1})
    monkeypatch.setenv("DBT_PROFILES_DIR", str(proj.dir))
    assert cli.main(["--project-dir", str(proj.dir), "build", "--env", "prod"]) == 0
    _write(proj, "CREATE TABLE analytics.gate AS SELECT 1 AS stop")
    proj.write_models({"events": INCREMENTAL_V2.replace("as t(id, v)", "as t(id, v)" + gate).replace("%} where", "%} and")})

    assert cli.main(["--project-dir", str(proj.dir), "build", "--env", "staging"]) == 1
    assert proj.query("SELECT * FROM analytics_physical._locks") == []
    saved = json.loads((proj.dir / "target" / "run_results.json").read_text("utf-8"))["args"]["vars"]
    assert (saved["_dbt_virtual_seeded"], saved["_dbt_virtual_retry"]) == ([], ["events"])

    table = f"events__{saved['_dbt_virtual_fps']['events']}"
    _write(proj, f"INSERT INTO analytics_physical._locks VALUES ('table:{table}', 'env:pr_a', "
                 "now()::timestamp, now()::timestamp + INTERVAL 1 DAY)")  # fmt: skip
    refused = proj.dbt("retry", expect_ok=False)
    assert refused.returncode != 0
    assert "another build is creating the same physical table" in refused.stdout

    # The other build is gone and the data is fixed: the clone the first run left is seeded again.
    _write(proj, "DELETE FROM analytics_physical._locks", "UPDATE analytics.gate SET stop = 0")
    retried = proj.dbt("retry")
    assert "never registered" in retried.stdout
    assert proj.query("SELECT id, v FROM analytics_staging.events ORDER BY id") == [(1, "a"), (2, "b"), (3, "c"), (4, "D")]
    assert proj.query("SELECT physical_identifier FROM analytics_physical._environments WHERE environment = 'staging'") == [
        (f"analytics_physical.{table}",)
    ]
    assert proj.query("SELECT * FROM analytics_physical._locks") == []
