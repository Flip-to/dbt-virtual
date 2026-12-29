"""Real dbt-duckdb: one writer per `interval` table (`docs/specs/20261229_interval_tracking.md`, section 2)."""

from __future__ import annotations

import json

import duckdb
import pytest

from tests.test_dbt_duckdb_regressions import PROJECT_YML, Project, make_project  # noqa: F401

CONFIG = """{{ config(materialized='incremental', incremental_strategy='delete+insert', unique_key='day',
    meta={'dbt_virtual': {'interval': {'column': 'day', 'start': '2026-01-01'}}}%s) }}
select date '2026-01-09' as day, 1 as id
"""
CHECK = "{{ dbt_virtual.check_run_lease() }}"


def _model(hooks: list[str]) -> str:
    return CONFIG % f", pre_hook={hooks!r}"


def _execute(p: Project, sql: str) -> None:
    con = duckdb.connect(p.db_path)
    con.execute(sql)
    con.close()


def _leases(p: Project) -> list[tuple]:
    return p.query("select owner from analytics_physical._locks where environment like 'table:%'")


def _hold(p: Project, table: str, owner: str) -> None:
    _execute(p, 
        f"insert into analytics_physical._locks values ('table:{table}', '{owner}', "
        "current_timestamp, current_timestamp + interval 1 hour)"
    )


def _table(p: Project) -> str:
    return p.query("select table_name from information_schema.tables where table_name like 'events__%'")[0][0]


def test_another_environment_or_a_promotion_stops_a_run_before_it_writes(make_project) -> None:  # noqa: F811
    p: Project = make_project({"events": _model([CHECK])})
    assert p.cli("build", "--env", "staging", "--release", "r1") == 0
    assert _leases(p) == []
    table = _table(p)
    _execute(p, f"update analytics_physical.{table} set id = 7")

    for owner in ("run:prod:abc", "promote:prod:someone"):
        _hold(p, table, owner)
        assert p.cli("build", "--env", "staging", "--full-refresh") != 0
        assert p.query(f"select id from analytics_physical.{table}") == [(7,)]
        assert _leases(p) == [(owner,)]
        _execute(p, "delete from analytics_physical._locks")

    # An earlier run of the same environment is taken over at once.
    _hold(p, table, "run:staging:cancelled")
    assert p.cli("build", "--env", "staging", "--full-refresh") == 0
    assert p.query(f"select id from analytics_physical.{table}") == [(1,)]
    assert _leases(p) == []


def test_a_run_that_lost_its_lease_does_not_write(make_project, capfd: pytest.CaptureFixture) -> None:  # noqa: F811
    steal = "update analytics_physical._locks set owner = 'run:staging:newer' where environment like 'table:%'"
    p: Project = make_project({"events": _model([CHECK])})
    assert p.cli("build", "--env", "staging") == 0
    table = _table(p)
    p.write_models({"events": _model([steal, CHECK])})
    capfd.readouterr()
    assert p.cli("build", "--env", "staging") != 0
    assert "lost the lease" in capfd.readouterr().out
    assert p.query("select table_name from information_schema.tables where table_name like 'events__%'") == [(table,)]


def test_promote_is_refused_while_a_run_writes_and_gives_its_lease_back(make_project) -> None:  # noqa: F811
    p: Project = make_project({"events": _model([CHECK])})
    assert p.cli("build", "--env", "staging", "--release", "r1") == 0
    promote = ("promote", "--from", "staging", "--to", "prod", "--release", "r1", "--skip-fingerprint-check")
    _hold(p, _table(p), "run:staging:writing")
    assert p.cli(*promote) != 0
    assert p.query("select count(*) from analytics_physical._environments where environment = 'prod'") == [(0,)]
    _execute(p, "delete from analytics_physical._locks")
    assert p.cli(*promote) == 0
    assert _leases(p) == []


def test_an_interval_model_without_the_check_is_refused(make_project, capfd: pytest.CaptureFixture) -> None:  # noqa: F811
    model = (CONFIG % "").replace("{{ config(", "{{ config(pre_hook=[], ")
    p: Project = make_project({"events": model})
    assert p.cli("build", "--env", "staging") != 0
    assert "have no lease check" in capfd.readouterr().out


def test_a_run_that_cannot_start_leaves_the_other_runs_alone(make_project) -> None:  # noqa: F811
    """`other` is held by production, so this run stops: it takes over nothing, and the CLI's cleanup after exit
    code 2 releases only what this run leased."""
    p: Project = make_project({"events": _model([CHECK]), "other": _model([CHECK])})
    assert p.cli("build", "--env", "staging") == 0
    tables = {name.split("__")[0]: name for (name,) in p.query(
        "select table_name from information_schema.tables where table_name like 'events__%' or table_name like 'other__%'")}
    _hold(p, tables["events"], "run:staging:live")
    _hold(p, tables["other"], "run:prod:abc")
    assert p.cli("build", "--env", "staging", "--full-refresh") == 2
    assert sorted(_leases(p)) == [("run:prod:abc",), ("run:staging:live",)]


def test_seeding_by_hand_respects_the_lease_of_a_live_run(make_project) -> None:  # noqa: F811
    p: Project = make_project({"events": _model([CHECK])})
    assert p.cli("build", "--env", "staging") == 0
    table = _table(p)
    # A table that is filling: it exists and is not registered yet.
    _execute(p, "delete from analytics_physical._environments")
    _hold(p, table, "run:staging:live")
    seed = p.dbt("run-operation", "virtual_seed_incremental_clones", "--args", "{model_names: [events]}",
                 "--vars", json.dumps({"_dbt_virtual_fps": {"events": table.split("__")[1]}, "_dbt_virtual_env": "staging"}),
                 expect_ok=False)  # fmt: skip
    assert seed.returncode != 0 and "run:staging:live" in seed.stdout
    assert p.query(f"select id from analytics_physical.{table}") == [(1,)]


@pytest.mark.parametrize("minutes", [10, -10])
def test_a_lease_past_its_half_is_renewed_before_the_model_writes(make_project, minutes: int) -> None:  # noqa: F811
    age = f"update analytics_physical._locks set expires_at = now()::timestamp + interval ({minutes}) minute"
    keep = "create or replace table analytics_physical.seen as select owner, expires_at > now()::timestamp + interval 100 minute as fresh from analytics_physical._locks"
    p: Project = make_project({"events": _model([age, CHECK, keep])})
    assert p.cli("build", "--env", "staging") == 0
    ((owner, fresh),) = p.query("select * from analytics_physical.seen")
    assert owner.startswith("run:staging:") and fresh


def test_dbt_retry_after_a_failed_run_leases_again(make_project, monkeypatch) -> None:  # noqa: F811
    gate = "\nwhere (select case when max(stop) = 1 then error('stop now') else true end from analytics.gate)"
    p: Project = make_project({"events": _model([CHECK]).rstrip() + gate + "\n"})
    monkeypatch.setenv("DBT_PROFILES_DIR", str(p.dir))
    _execute(p, "create schema if not exists analytics; create table analytics.gate as select 0 as stop")
    assert p.cli("build", "--env", "staging") == 0
    _execute(p, "update analytics.gate set stop = 1")
    assert p.cli("run", "--env", "staging") == 1
    assert _leases(p) == []
    _execute(p, "update analytics.gate set stop = 0")
    p.dbt("retry")
    assert _leases(p) == []


def test_promote_reads_the_release_and_audits_under_its_lease(make_project, capfd: pytest.CaptureFixture) -> None:  # noqa: F811
    p: Project = make_project({"events": _model([CHECK])})
    assert p.cli("build", "--env", "staging", "--release", "r1") == 0
    _hold(p, _table(p), "run:staging:writing")
    capfd.readouterr()
    assert p.cli("promote", "--from", "staging", "--to", "prod", "--release", "r1", "--skip-fingerprint-check", "--audit") != 0
    out = capfd.readouterr().out
    assert "holds the same physical table" in out and "audit" not in out.split("Acquired lock")[1].split("holds the same")[0].lower()
    # The environment's lock is free again too.
    assert p.query("select owner from analytics_physical._locks") == [("run:staging:writing",)]


def test_drop_env_removes_the_leases_of_its_runs(make_project) -> None:  # noqa: F811
    p: Project = make_project({"events": _model([CHECK])})
    assert p.cli("build", "--env", "pr_1", "--target", "staging") == 0
    for table, owner in (("a", "run:pr_1:killed"), ("b", "run:pr_10:live")):
        _hold(p, table, owner)
    p.operation("virtual_drop_env", {"env": "pr_1"})
    assert _leases(p) == [("run:pr_10:live",)]


def _dbt_vars(table: str) -> str:
    return json.dumps({"_dbt_virtual_fps": {"events": table.split("__")[1]}, "_dbt_virtual_env": "staging"})


@pytest.mark.parametrize("cli", [True, False], ids=["cli", "dbt"])
def test_the_projects_own_seed_hook_leases_before_it_drops(make_project, cli: bool) -> None:  # noqa: F811
    """The root project's hook runs before the package's. The table another run is filling is not registered yet."""
    p: Project = make_project({"events": _model([CHECK])})
    assert p.cli("build", "--env", "staging") == 0
    table = _table(p)
    _execute(p, "delete from analytics_physical._environments; delete from analytics_physical._releases")
    _execute(p, f"update analytics_physical.{table} set id = 7")
    _hold(p, table, "run:prod:live")
    if cli:
        assert p.cli("build", "--env", "staging") != 0
    else:
        refused = p.dbt("build", "--target", "staging", "--vars", _dbt_vars(table), expect_ok=False)
        assert "holds the same physical table" in refused.stdout
    assert p.query(f"select id from analytics_physical.{table}") == [(7,)]
    assert _leases(p) == [("run:prod:live",)]


def _set_project(p: Project, old: str, new: str) -> None:
    assert old in PROJECT_YML
    (p.dir / "dbt_project.yml").write_text(PROJECT_YML.replace(old, new), encoding="utf-8")


@pytest.mark.parametrize(
    ("wrote", "mode"), [(True, "batch"), (False, "batch"), (True, "per_model")], ids=["after-its-write", "before-its-write", "per_model"]
)
def test_a_taken_over_run_neither_drops_nor_registers_the_newer_runs_table(make_project, wrote: bool, mode: str) -> None:  # noqa: F811
    p: Project = make_project({"events": _model([CHECK])})
    assert p.cli("build", "--env", "staging") == 0
    table = _table(p)
    # A partial table that is gone: this run notes that it creates it, and drops it again when it fails.
    for registry in ("_environments", "_releases"):
        _execute(p, f"update analytics_physical.{registry} set build_quality = 'partial'")
    _execute(p, f"drop view analytics_staging.events; drop table analytics_physical.{table}")
    create = f"create or replace table analytics_physical.{table} as select date '2026-01-09' as day, 42 as id"
    (p.dir / "macros" / "newer_run.sql").write_text(
        "{% macro newer_run() %}{% if execute %}"
        "{% do dbt_virtual.exec_sql_statement(\"update analytics_physical._locks set owner = 'run:staging:newer' where environment like 'table:%'\") %}"
        f"{{% do dbt_virtual.exec_sql_statement(\"{create}\") %}}"
        "{% endif %}{% endmacro %}", encoding="utf-8",
    )  # fmt: skip
    if wrote:
        model = _model([CHECK])
    else:
        model = _model(["{{ newer_run() }}", CHECK])
    p.write_models({"events": model})
    project = PROJECT_YML.replace("    use_ctas", f"    registry_write_mode: {mode}\n    use_ctas")
    if wrote:  # between the model's write and its registration
        project = project.replace("    +post-hook:\n", '    +post-hook:\n      - "{{ newer_run() }}"\n')
    (p.dir / "dbt_project.yml").write_text(project, encoding="utf-8")
    failed = p.dbt("build", "--target", "staging", "--vars", _dbt_vars(table), expect_ok=False)
    assert ("a newer run took over" if wrote else "lost the lease") in failed.stdout
    assert p.query(f"select id from analytics_physical.{table}") == [(42,)]
    assert p.query("select build_quality from analytics_physical._environments") == [("partial",)]
    assert _leases(p) == [("run:staging:newer",)]


def test_a_project_that_also_lists_the_flush_hook_builds(make_project) -> None:  # noqa: F811
    p: Project = make_project({"events": _model([CHECK])})
    _set_project(p, "vars:\n", "on-run-end:\n  - \"{{ dbt_virtual.flush_registry(results) }}\"\nvars:\n")
    assert p.cli("build", "--env", "staging", "--release", "r1") == 0
    assert _leases(p) == []
    assert p.query("select model_name from analytics_physical._releases") == [("events",)]


def test_a_newer_run_that_starts_between_the_two_hooks_keeps_the_table(make_project) -> None:  # noqa: F811
    p: Project = make_project({"events": _model([CHECK])})
    assert p.cli("build", "--env", "staging") == 0
    _execute(p, f"update analytics_physical.{_table(p)} set id = 7")
    steal = "update analytics_physical._locks set owner = 'run:staging:newer' where environment like 'table:%'"
    seed = '  - "{{ dbt_virtual.seed_incremental_clones() }}"\n'
    _set_project(p, seed, f'{seed}  - "{steal}"\n')
    assert p.cli("build", "--env", "staging", "--full-refresh") != 0
    assert p.query(f"select id from analytics_physical.{_table(p)}") == [(7,)]
    assert _leases(p) == [("run:staging:newer",)]
