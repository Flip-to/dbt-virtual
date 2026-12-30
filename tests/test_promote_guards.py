"""Promotion guards: an incomplete table can never be promoted (macro harness, BigQuery adapter).

a) fingerprints must match the target environment's code;
b) windowed / `--empty` builds are registered as `build_quality = 'partial'` and refused;
c) releases are sealed by `dbt-virtual build --release` after a successful `dbt build`;
d) the audit compares BigQuery partitions of the candidate with the current target table.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from unittest.mock import patch

import duckdb
import pytest

from dbt_virtual.cli import main
from dbt_virtual.fingerprint import compute_manifest_fingerprints
from dbt_virtual.planner import classify_plan_actions
from tests.test_macros_execution import FakeRelation, FakeResult, MacroTestHarness


def _harness(**cfg) -> MacroTestHarness:
    harness = MacroTestHarness(
        vars_dict={
            "dbt_virtual": {
                "physical_schema": "analytics_physical",
                "base_environment": "prod",
                "env_schemas": {"staging": "analytics_staging", "prod": "analytics"},
                **cfg,
            }
        }
    )
    for table in ("orders__fp1", "events__fp2"):
        harness.existing_relations.add(("test_proj", "analytics_physical", table))
    return harness


# (model, type, fingerprint, physical id, routine ddl, tier, schema_key, build_quality, sealed_at)
def _release_rows(*, quality: str | None = "full", sealed: str | None = "2026-11-04") -> list[tuple]:
    return [
        ("orders", "model", "fp1", "analytics_physical.orders__fp1", None, 2, None, quality, sealed),
        ("events", "model", "fp2", "analytics_physical.events__fp2", None, 2, None, quality, sealed),
    ]


def _promote(harness: MacroTestHarness, rows: list[tuple], **kwargs) -> None:
    harness.query_responses.extend([FakeResult(rows), FakeResult([])])
    harness.call_macro(
        "virtual_promote", from_env="staging", to_env="prod", release_id=kwargs.pop("release_id", "r1"), **kwargs
    )


def _assert_refused(harness: MacroTestHarness, match: str, **kwargs) -> None:
    with pytest.raises(RuntimeError, match=match):
        _promote(harness, **kwargs)
    ddl = [q for q in harness.executed_queries[1:] if not q.startswith("SELECT")]
    assert ddl == [], "a refused promote must not change anything"


# -- (a) fingerprint must match the target environment's code ------------------------------------


def test_promote_refuses_release_built_from_other_code() -> None:
    harness = _harness()
    expected = json.dumps({"orders": "fp1", "events": "fp_other"})
    _assert_refused(harness, r"fingerprint differs from the prod code.*events \(release fp2, prod code fp_other\)",
                    rows=_release_rows(), expected_fps_json=expected)


def test_promote_refuses_release_row_that_is_not_in_the_target_code() -> None:
    harness = _harness()
    _assert_refused(harness, r"events \(fp2, not a virtual model of this project\)",
                    rows=_release_rows(), expected_fps_json=json.dumps({"orders": "fp1"}))


def test_promote_with_matching_fingerprints_works_and_the_check_is_optional() -> None:
    harness = _harness()
    _promote(harness, _release_rows(), expected_fps_json=json.dumps({"orders": "fp1", "events": "fp2", "extra": "x"}))
    assert any("CREATE OR REPLACE VIEW `test_proj`.`analytics`.`orders`" in q for q in harness.executed_queries)
    manual = _harness()
    _promote(manual, _release_rows())  # no expected_fps_json: manual use
    assert any("`analytics`.`events`" in q for q in manual.executed_queries)


# -- (b) partial builds are marked and refused ---------------------------------------------------


def _sync_sql(harness: MacroTestHarness, **vars_) -> str:
    harness.vars_dict.update({"_dbt_virtual_fps": {"orders": "fp1"}, "_dbt_virtual_release": "r1", **vars_})
    harness.model = {"name": "orders", "config": {"materialized": "table", "virtual_env": True}}
    harness.this = FakeRelation("test_proj", "analytics_physical", "orders__fp1")
    return harness.call_macro("sync_env_view")


def _qualities(sql: str) -> tuple[int, int]:
    """How often the environment row and the release row say `full` and `partial`: one statement each. A partial
    table also marks its earlier rows (`mark_tables_partial_sql`)."""
    sql, marks = re.subn(r"UPDATE \S+ SET build_quality = 'partial' WHERE [^;]*;", "", sql)
    assert marks == (2 if "'partial'" in sql else 0)
    assert "SET build_quality =" not in sql.split("WHEN MATCHED")[0]
    return sql.count("'full'"), sql.count("'partial'")


def test_sync_env_view_marks_full_builds_full() -> None:
    assert _qualities(_sync_sql(_harness())) == (2, 0)


def test_sync_env_view_marks_windowed_builds_partial() -> None:
    harness = _harness(partial_build_vars=["backfill_start", "ci_core_window_start"])
    assert _qualities(_sync_sql(harness, ci_core_window_start="2026-11-01")) == (0, 2)
    # a declared var that is not set is a full build
    assert _qualities(_sync_sql(_harness(partial_build_vars=["backfill_start"]))) == (2, 0)


def test_sync_env_view_marks_empty_and_explicit_partial_builds() -> None:
    harness = _harness()
    harness.flags = type("Flags", (), {"FULL_REFRESH": False, "EMPTY": True})()
    assert _qualities(_sync_sql(harness)) == (0, 2)
    assert _qualities(_sync_sql(_harness(), _dbt_virtual_partial=True)) == (0, 2)


@pytest.mark.parametrize("args", [{"event_time_start": "2026-11-01"}, {"event_time_end": "2026-11-01"}, {"sample": "3 days"}])
def test_event_time_flags_and_sample_are_a_window(args) -> None:
    harness = _harness()
    harness.context_extras["invocation_args_dict"] = args
    assert _qualities(_sync_sql(harness)) == (0, 2)


@pytest.mark.parametrize("name", ["_dbt_virtual_start", "_dbt_virtual_end"])
def test_the_cli_start_and_end_are_a_window(name) -> None:
    assert _qualities(_sync_sql(_harness(), **{name: "1 week ago"})) == (0, 2)
    assert _qualities(_sync_sql(_harness(), **{name: ""})) == (2, 0)


def test_promote_refuses_partial_rows() -> None:
    harness = _harness()
    rows = _release_rows()
    rows[1] = (*rows[1][:7], "partial", rows[1][8])
    _assert_refused(harness, r"built partially.*: events", rows=rows)
    # the same applies to a promote from an environment (no release): quality is the 8th column
    env_harness = _harness()
    env_harness.query_responses.append(FakeResult([("events", "model", "fp2", "analytics_physical.events__fp2", None, 2, None, "partial")]))
    with pytest.raises(RuntimeError, match="built partially"):
        env_harness.call_macro("virtual_promote", from_env="staging", to_env="prod", release_id="")


def test_promote_refuses_a_complete_release_whose_table_was_rebuilt_partially_since() -> None:
    harness = _harness()
    latest = [("analytics_physical.orders__fp1", "full"), ("analytics_physical.events__fp2", "partial")]
    harness.query_responses.extend([FakeResult(_release_rows()), FakeResult(latest)])
    with pytest.raises(RuntimeError, match=r"built partially.*: events\."):
        harness.call_macro("virtual_promote", from_env="staging", to_env="prod", release_id="r1")


def test_promote_deploys_a_view_again_that_the_target_holds_as_partial() -> None:
    row = ("recent", "view", "fp1", "analytics.recent")
    ddl = "CREATE OR REPLACE VIEW `test_proj`.`__DBT_VIRTUAL_ENV_SCHEMA__`.`recent` AS SELECT 1"
    for quality, deployed in (("partial", True), ("full", False)):
        harness = _harness()
        harness.query_responses.extend(
            [FakeResult([(*row, ddl, 2, None, "full", "2026-11-04")]), FakeResult([(*row, None, quality)])]
        )
        harness.call_macro("virtual_promote", from_env="staging", to_env="prod", release_id="r1")
        assert any(q.startswith("CREATE OR REPLACE VIEW") for q in harness.executed_queries) is deployed

    # The release holds no DDL: the cut view stays, and stays `partial`.
    harness = _harness()
    harness.query_responses.extend(
        [FakeResult([(*row, None, 2, None, "full", "2026-11-04")]), FakeResult([(*row, None, "partial")])]
    )
    harness.call_macro("virtual_promote", from_env="staging", to_env="prod", release_id="r1")
    pointer = next(q for q in harness.executed_queries if q.lstrip().startswith("MERGE"))
    assert "'partial'" in pointer and "'full'" not in pointer


def test_a_cut_view_without_ddl_in_the_release_stays_partial_on_postgres_and_in_a_rollback() -> None:
    row = ("recent", "view", "fp1", "analytics.recent")
    cfg = {"physical_schema": "analytics_physical", "env_schemas": {"prod": "analytics"}}
    postgres = MacroTestHarness(vars_dict={"dbt_virtual": cfg}, adapter_type="postgres")
    postgres.query_responses.extend(
        [FakeResult([(*row, None, 2, None, "full", "2026-11-04")]), FakeResult([(*row, None, "partial")])]
    )
    postgres.call_macro("virtual_promote", from_env="staging", to_env="prod", release_id="r1")
    pointer = next(q for q in postgres.executed_queries if "INSERT INTO" in q and "_environments" in q)
    assert "'partial'" in pointer and "'full'" not in pointer

    harness = _harness()

    def answer(sql: str):
        if "routine_ddl_template" in sql and sql.lstrip().startswith("SELECT"):
            return [(*row, None, None, "full")], []
        if "schema_key, build_quality" in sql and "_environments" in sql and sql.lstrip().startswith("SELECT"):
            return [("recent", "view", None, "partial")], []
        return [], []

    harness.query_executor = answer
    harness.call_macro("virtual_rollback", env="prod", to_release="r1")
    pointer = next(q for q in harness.executed_queries if q.lstrip().startswith("MERGE"))
    assert "'partial'" in pointer and "'full'" not in pointer


def test_rollback_does_not_deploy_the_cut_view_of_a_release_that_has_a_complete_one() -> None:
    harness = _harness()

    def answer(sql: str):
        if "routine_ddl_template" in sql and sql.lstrip().startswith("SELECT"):
            view = ("recent", "view", "fp1", "analytics.recent")
            return [(*view, "CREATE VIEW complete", None, "full"), (*view, "CREATE VIEW cut", None, "partial")], []
        return [], []

    harness.query_executor = answer
    harness.call_macro("virtual_rollback", env="prod", to_release="r1")
    assert "CREATE VIEW complete" in harness.executed_queries
    assert "CREATE VIEW cut" not in harness.executed_queries


def test_rollback_records_the_latest_quality_of_a_table() -> None:
    row = ("orders", "model", "fp1", "analytics_physical.orders__fp1")
    for in_release, latest, recorded in (("partial", "full", "full"), ("full", "partial", "partial"), ("partial", None, "partial")):
        harness = _harness()

        def answer(sql: str, in_release=in_release, latest=latest):
            if "PARTITION BY physical_identifier" in sql:
                return [(row[3], latest)], []
            if "routine_ddl_template" in sql and sql.lstrip().startswith("SELECT"):
                return [(*row, None, None, in_release)], []
            return [], []

        harness.query_executor = answer
        harness.call_macro("virtual_rollback", env="prod", to_release="r1")
        pointer = next(q for q in harness.executed_queries if q.lstrip().startswith("MERGE"))
        assert f"'{recorded}'" in pointer and f"'{'full' if recorded == 'partial' else 'partial'}'" not in pointer


def test_promote_writes_the_quality_with_the_pointer() -> None:
    harness = _harness()
    _promote(harness, _release_rows())
    pointers = [q for q in harness.executed_queries if q.lstrip().startswith("MERGE")]
    assert len(pointers) == 2 and all("'full'" in q for q in pointers)
    assert not any("SET build_quality =" in q for q in harness.executed_queries)


def test_export_state_lists_partial_physical_tables_by_latest_registration() -> None:
    harness = _harness()
    for registry in ("_environments", "_releases"):
        harness.existing_relations.add((harness.target["database"], "analytics_physical", registry))
    harness.query_responses.extend(
        [
            FakeResult([]),  # env pointers
            FakeResult([]),  # existing tables
            FakeResult(  # the latest registration of each table
                [("analytics_physical.orders__fp1", "partial"), ("analytics_physical.events__fp2", "full")]
            ),
        ]
    )
    harness.call_macro("virtual_export_state", env="staging", base_env="prod")
    state = json.loads(next(m for m in harness.logs if "DBT_VIRTUAL_STATE_JSON:" in m).split(":", 1)[1])
    assert state["partial_physical_tables"] == ["orders__fp1"]
    assert state["registered_physical_tables"] == ["events__fp2", "orders__fp1"]
    # A table rebuilt in full after a partial build counts as full.
    con = duckdb.connect()
    con.execute("create schema analytics_physical")
    for registry, ts in (("_environments", "updated_at"), ("_releases", "created_at")):
        con.execute(
            f"create table analytics_physical.{registry}"
            f"(physical_identifier text, build_quality text, resource_type text, {ts} timestamp)"
        )
    con.execute("insert into analytics_physical._releases values ('p.e', 'partial', 'model', '2026-01-01')")
    con.execute("insert into analytics_physical._environments values ('p.e', 'full', 'model', '2026-01-02')")
    query = next(q for q in harness.executed_queries if "ROW_NUMBER" in q)
    assert con.execute(re.sub(r"`[^`]*`\.`|`", "", query)).fetchall() == [("p.e", "full")]
    # A later row without a quality (`adopt`) does not clear the mark of a table built over a window.
    con.execute("insert into analytics_physical._environments values ('p.e', 'partial', 'model', '2026-01-03')")
    con.execute("insert into analytics_physical._releases values ('p.e', null, 'model', '2026-01-04')")
    assert con.execute(re.sub(r"`[^`]*`\.`|`", "", query)).fetchall() == [("p.e", "partial")]


def _node(name: str, sql: str) -> dict:
    return {
        "unique_id": f"model.p.{name}",
        "name": name,
        "resource_type": "model",
        "compiled_code": sql,
        "config": {"materialized": "table", "virtual_env": True},
        "depends_on": {"nodes": []},
        "package_name": "p",
    }


def test_planner_never_reuses_a_partial_table() -> None:
    fps = compute_manifest_fingerprints({"nodes": {"model.p.events": _node("events", "select 1 as id")}})
    phys = fps["model.p.events"].physical_identifier
    kwargs = {"existing_physical_tables": {phys}, "registered_physical_tables": {phys}}
    assert classify_plan_actions(fps, **kwargs)["model.p.events"].action == "REUSE"
    assert classify_plan_actions(fps, **kwargs, partial_physical_tables={phys})["model.p.events"].action == "FULL_BUILD"
    # state pointers alone (no catalog snapshot) count as evidence the table exists: still not reusable
    pointers = classify_plan_actions(
        fps, env_state={"events": fps["model.p.events"].fingerprint}, partial_physical_tables={phys}
    )
    assert pointers["model.p.events"].action == "FULL_BUILD"


def test_planner_does_not_seed_an_incremental_from_a_partial_base_table() -> None:
    node = _node("events", "select 1 as id")
    node["config"] = {"materialized": "incremental", "virtual_env": True}
    fps = compute_manifest_fingerprints({"nodes": {"model.p.events": node}})
    base = {"events": "basefp"}
    tables = {"events__basefp"}
    seeded = classify_plan_actions(fps, base_env_state=base, existing_physical_tables=tables)
    assert seeded["model.p.events"].action == "SEED_INCREMENTAL"
    partial = classify_plan_actions(
        fps, base_env_state=base, existing_physical_tables=tables, partial_physical_tables=tables
    )
    assert partial["model.p.events"].action == "FULL_BUILD"


# -- (c) sealed releases -------------------------------------------------------------------------


def test_snapshot_release_seals_the_release() -> None:
    harness = _harness()
    harness.query_responses.extend(
        [
            FakeResult([]),  # models already in the release
            FakeResult([("orders", "model", "fp1", "analytics_physical.orders__fp1", None, None)]),
        ]
    )
    harness.call_macro(
        "virtual_snapshot_release",
        env="staging",
        release_id="r1",
        models_json=json.dumps({"orders": {"materialized": "table", "fingerprint": "fp1"}}),
    )
    insert = next(q for q in harness.executed_queries if q.startswith("INSERT INTO"))
    assert "build_quality" in insert and "NULL, 'full')" in insert
    assert harness.executed_queries[-1].startswith("UPDATE `test_proj`.`analytics_physical`._releases")
    assert "SET sealed_at =" in harness.executed_queries[-1]
    assert "release_id = 'r1' AND sealed_at IS NULL" in harness.executed_queries[-1]


def test_snapshot_release_drops_the_partial_row_of_an_object_built_again() -> None:
    harness = _harness()
    harness.query_responses.append(FakeResult([("recent", "partial"), ("recent", "full"), ("totals", "partial")]))
    harness.call_macro("virtual_snapshot_release", env="staging", release_id="r1", models_json="{}")
    superseded = [q for q in harness.executed_queries if q.startswith("DELETE") and "build_quality = 'partial'" in q]
    assert len(superseded) == 1 and "model_name IN ('recent')" in superseded[0]


@pytest.mark.parametrize("promoted", [False, True])
def test_snapshot_release_keeps_one_version_of_each_object(promoted: bool) -> None:
    harness = _harness()

    def row(name: str, fp: str, env: str = "staging", status: str = "candidate", quality: str = "full") -> tuple:
        return (name, quality, fp, env, status)

    # {name: (planned fingerprint, the pointer's, rows of the release)}
    cases = {
        "changed": ("fp2", "fp2", [row("changed", "fp1"), row("changed", "fp2")]),
        "reverted": ("fp1", "fp1", [row("reverted", "fp1"), row("reverted", "failed")]),
        # Its row at fp1 was replaced by a failed build, the pointer is back at fp1.
        "reused": ("fp1", "fp1", [row("reused", "failed", status="failed")]),
        "other_env": ("fp2", "fp2", [row("other_env", "fp1", env="pr_1"), row("other_env", "fp2")]),
        "promoted": ("fp2", "fp2", [row("promoted", "fp1", status="promoted"), row("promoted", "fp2")]),
        "promoted_only": ("fp3", "fp3", [row("promoted_only", "fp1", status="promoted"), row("promoted_only", "failed", status="failed")]),
        # Another release moved the pointer while this one was built.
        "moved_on": ("fp1", "fp9", [row("moved_on", "fp1")]),
        "moved_far": ("fp2", "fp9", [row("moved_far", "fp1")]),
        "not_selected": ("fp2", "fp1", [row("not_selected", "fp0"), row("not_selected", "fp1")]),
        "cut": ("fp2", "fp2", [row("cut", "fp1", quality="partial"), row("cut", "fp2", quality="partial"), row("cut", "fp2")]),
        "v": ("fp2", "fp2", [row("v", "fp1"), row("v", "fp2")]),
    }
    if promoted:  # in one location, and this one still has the candidate: it stays, although the environment moved on
        cases["half"] = ("fp2", "fp2", [row("half", "fp1")])
    else:
        del cases["promoted"], cases["promoted_only"]
    pointers = [(n, "view" if n == "v" else "model", ptr, f"analytics_physical.{n}__{ptr}", None, "full") for n, (_, ptr, _) in cases.items()]
    harness.query_responses.extend([FakeResult([r for *_, rows in cases.values() for r in rows]), FakeResult(pointers)])
    models = {name: {"materialized": "table", "fingerprint": fp} for name, (fp, *_) in cases.items()}
    harness.call_macro("virtual_snapshot_release", env="staging", release_id="r1", models_json=json.dumps(models))

    moved = [q for q in harness.executed_queries if "ELSE 'expired' END, release_id = 'r1:superseded'" in q and "status = 'expired'" not in q]
    assert len(moved) == 1 and "release_id = 'r1' AND source_environment = 'staging' AND status IN ('candidate', 'failed')" in moved[0]
    assert re.findall(r"model_name = '(\w+)' AND fingerprint = '(\w+)'", moved[0]) == [
        ("changed", "fp1"), ("reverted", "failed"), ("reused", "failed"), *([("promoted_only", "failed")] if promoted else []),
        ("not_selected", "fp0"), ("cut", "fp1"), ("v", "fp1"),
    ]  # fmt: skip
    # Before the partial rows are deleted: that `DELETE` does not look at the version.
    partial = next(q for q in harness.executed_queries if q.startswith("DELETE") and "build_quality = 'partial'" in q)
    assert "model_name IN ('cut')" in partial
    assert harness.executed_queries.index(moved[0]) < harness.executed_queries.index(partial)
    inserted = [q for q in harness.executed_queries if q.startswith("INSERT INTO")]
    # A promoted release gets no new row: a rollback to it would deploy it.
    assert [re.findall(r"NULL, '(\w+)', 'model', 2, '(\w+)'", q) for q in inserted] == ([] if promoted else [[("reused", "fp1")]])


def test_snapshot_release_does_not_seal_a_version_that_failed() -> None:
    def snapshot(failed: list[tuple], project: str = "abc") -> tuple[list[str], list[str]]:
        harness = _harness()
        for n in project:
            node = {"name": n, "resource_type": "model", "config": {"materialized": "table", "virtual_env": True}}
            harness.graph["nodes"][f"model.p.{n}"] = node
        rows = [("a", "full", "fp1", "staging", "failed"), ("b", "full", "fp1", "staging", "candidate")]
        answers = {
            "SELECT model_name, build_quality, fingerprint, source_environment": rows,
            "SELECT model_name, resource_type, fingerprint, physical_identifier": [
                (n, "model", "fp1", f"analytics_physical.{n}__fp1", None, "full") for n in "abc"
            ],
            "SELECT DISTINCT model_name, fingerprint": failed,
        }
        harness.query_executor = lambda sql: (next((r for q, r in answers.items() if sql.strip().startswith(q)), []), None)
        models = {n: {"materialized": "table", "fingerprint": "fp1"} for n in project}
        blocked = harness.call_macro("virtual_snapshot_release", env="staging", release_id="r1", models_json=models)
        return blocked, harness.executed_queries

    # `c` failed in another release and has no row in this one yet. An earlier seal of this one goes too.
    blocked, queries = snapshot([("a", "fp1"), ("c", "fp1")])
    assert blocked == ["a", "c"] and not any("SET sealed_at = CURRENT" in q for q in queries)
    assert any("SET sealed_at = NULL WHERE release_id = 'r1'" in q for q in queries)
    # Another version of `a` failed, not the one in the release.
    blocked, queries = snapshot([("a", "fp0")])
    assert blocked == [] and any("SET sealed_at = CURRENT" in q for q in queries)
    # `a` failed and was deleted from the project: it leaves the release.
    blocked, queries = snapshot([("a", "fp1")], project="bc")
    moved = [q for q in queries if "release_id = 'r1:superseded'" in q and "status IN ('candidate', 'failed')" in q]
    assert blocked == [] and len(moved) == 1 and "(model_name = 'a' AND fingerprint = 'fp1')" in moved[0]


def test_snapshot_release_stops_when_only_a_partial_build_recorded_the_ddl() -> None:
    harness = _harness()
    harness.query_responses.extend(
        [
            FakeResult([]),  # models already in the release
            FakeResult([("recent", "view", "fp1", "analytics_staging.recent", None, "full")]),
            FakeResult([]),  # latest quality of each table
            FakeResult([("recent", "fp1", "CREATE VIEW cut", "partial")]),
        ]
    )
    models = json.dumps({"recent": {"materialized": "view", "fingerprint": "fp1"}})
    with pytest.raises(RuntimeError, match="only a partial build recorded the DDL of recent"):
        harness.call_macro("virtual_snapshot_release", env="staging", release_id="r1", models_json=models)
    assert not any(q.startswith("INSERT INTO") for q in harness.executed_queries)


def test_promote_refuses_an_unsealed_release_unless_allowed() -> None:
    unsealed = _release_rows(sealed=None)
    _assert_refused(_harness(), r"release r1 is not sealed", rows=unsealed)
    allowed = _harness()
    _promote(allowed, unsealed, allow_unsealed=True)
    assert any("`analytics`.`orders`" in q for q in allowed.executed_queries)
    sealed = _harness()
    _promote(sealed, _release_rows())
    assert any("`analytics`.`orders`" in q for q in sealed.executed_queries)


def test_legacy_releases_are_refused_only_when_require_sealed() -> None:
    legacy = _release_rows(quality=None, sealed=None)
    _assert_refused(_harness(), r"has no seal.*virtual_seal_release", rows=legacy, require_sealed=True)
    relaxed = _harness()
    _promote(relaxed, legacy, require_sealed=False)
    assert any("`analytics`.`orders`" in q for q in relaxed.executed_queries)
    # a legacy-shaped row (6 columns, as older callers and registries return) behaves the same
    short = _harness()
    _promote(short, [row[:6] for row in _release_rows()])
    assert any("`analytics`.`orders`" in q for q in short.executed_queries)


def test_refused_promote_releases_the_lease_lock() -> None:
    harness = _harness()
    harness.query_responses.extend(
        [FakeResult([]), FakeResult([("cli@host", "2999-01-01T00:00:00Z")])]
    )
    harness.query_responses.append(FakeResult(_release_rows(sealed=None)))
    with pytest.raises(RuntimeError, match="not sealed"):
        harness.call_macro(
            "virtual_promote", from_env="staging", to_env="prod", release_id="r1", lock=True, lock_owner="cli@host"
        )
    assert harness.executed_queries[-1].startswith("DELETE FROM `test_proj`.`analytics_physical`._locks")


def test_seal_release_operation() -> None:
    harness = _harness()
    harness.call_macro("virtual_seal_release", release_id="v_old")
    assert "SET sealed_at =" in harness.executed_queries[-1]
    assert "release_id = 'v_old'" in harness.executed_queries[-1]


# -- (d) partition coverage audit ----------------------------------------------------------------


def _audit(harness: MacroTestHarness, coverage_ids: list[str], **kwargs) -> None:
    harness.query_responses.extend(
        [
            FakeResult([("events", "analytics_physical.events__fp2")]),  # candidates
            FakeResult([("events", "analytics_physical.events__fp1")]),  # current target
            FakeResult([(100,)]),  # candidate rows
            FakeResult([(100,)]),  # target rows
            FakeResult([(pid,) for pid in coverage_ids]),  # partitions the candidate lacks
        ]
    )
    harness.call_macro("virtual_audit", from_env="staging", to_env="prod", **kwargs)


def test_audit_fails_when_candidate_lacks_target_partitions() -> None:
    harness = _harness()
    with pytest.raises(RuntimeError) as exc:
        _audit(harness, ["20261101", "20261102", "20261103", "20261105"])
    message = str(exc.value)
    assert "lacks 4 partition(s) that prod has: 20261101..20261103 (3), 20261105" in message
    sql = harness.executed_queries[-1]
    assert "`test_proj`.`analytics_physical`.INFORMATION_SCHEMA.PARTITIONS" in sql
    assert "table_name = 'events__fp1'" in sql and "table_name = 'events__fp2'" in sql
    assert "'__NULL__', '__UNPARTITIONED__'" in sql


def test_audit_ignores_partitions_before_coverage_ignore_before() -> None:
    _audit(_harness(), ["20200101", "20200102", "202010"], coverage_ignore_before="2026-01-01")
    configured = _harness(coverage_ignore_before="2026-11-02")
    with pytest.raises(RuntimeError, match=r"lacks 1 partition\(s\).*20261103.*partitions before 2026-11-02 ignored"):
        _audit(configured, ["20261101", "20261103"])


def test_audit_coverage_is_skipped_outside_bigquery_and_when_disabled() -> None:
    pg = MacroTestHarness(
        adapter_type="postgres",
        vars_dict={"dbt_virtual": {"physical_schema": "analytics_physical"}},
    )
    pg.query_responses.extend(
        [
            FakeResult([("events", "analytics_physical.events__fp2")]),
            FakeResult([("events", "analytics_physical.events__fp1")]),
            FakeResult([(100,)]),
            FakeResult([(100,)]),
        ]
    )
    pg.call_macro("virtual_audit", from_env="staging", to_env="prod")
    assert len(pg.executed_queries) == 4
    assert any("partition coverage check skipped" in m for m in pg.logs)

    bq = _harness()
    _audit(bq, ["20261101"], check_coverage=False)
    assert not any("INFORMATION_SCHEMA.PARTITIONS" in q for q in bq.executed_queries)


def test_promote_audit_runs_the_coverage_check() -> None:
    harness = _harness()
    harness.query_responses.extend(
        [
            FakeResult(_release_rows()),
            FakeResult([("events", "analytics_physical.events__fp2")]),
            FakeResult([("events", "analytics_physical.events__fp1")]),
            FakeResult([(100,)]),
            FakeResult([(100,)]),
            FakeResult([("20261101",)]),
        ]
    )
    with pytest.raises(RuntimeError, match="lacks 1 partition"):
        harness.call_macro(
            "virtual_promote", from_env="staging", to_env="prod", release_id="r1", audit=True,
            coverage_ignore_before="2026-01-01",
        )


# -- CLI -----------------------------------------------------------------------------------------


def _manifest(tmp_path: Path) -> None:
    (tmp_path / "target").mkdir()
    (tmp_path / "target" / "manifest.json").write_text(
        json.dumps({"nodes": {"model.p.events": _node("events", "select 1 as id")}}), encoding="utf-8"
    )


def _promote_cli(tmp_path: Path, *args: str) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake_run_dbt(cmd: list[str], project_dir: Path) -> int:
        calls.append(cmd)
        return 0

    with patch("dbt_virtual.cli._run_dbt", side_effect=fake_run_dbt):
        assert main(["--project-dir", str(tmp_path), "promote", "--release", "r1", *args]) == 0
    return calls


def _operation_args(calls: list[list[str]]) -> dict:
    op = next(c for c in calls if c[:2] == ["run-operation", "virtual_promote"])
    return json.loads(op[op.index("--args") + 1])


def test_cli_promote_passes_the_target_code_fingerprints_by_default(tmp_path: Path) -> None:
    _manifest(tmp_path)
    calls = _promote_cli(tmp_path)
    assert calls[0] == ["compile", "--target", "prod"]
    args = _operation_args(calls)
    expected = json.loads(args["expected_fps_json"])
    fps = compute_manifest_fingerprints(json.loads((tmp_path / "target" / "manifest.json").read_text()))
    assert expected == {"events": fps["model.p.events"].fingerprint}
    assert args["audit"] is True  # --to is the base environment
    assert args["require_sealed"] is True and args["allow_unsealed"] is False
    assert args["check_coverage"] is True


def test_cli_promote_options(tmp_path: Path) -> None:
    _manifest(tmp_path)
    skipped = _promote_cli(tmp_path, "--skip-fingerprint-check", "--to", "prod")
    assert [c[0] for c in skipped] == ["run-operation"]
    assert "expected_fps_json" not in _operation_args(skipped)

    staging = _promote_cli(tmp_path, "--to", "pr_9", "--compile-target", "staging", "--no-require-sealed")
    assert staging[0] == ["compile", "--target", "staging"]
    args = _operation_args(staging)
    assert args["audit"] is False and args["require_sealed"] is False

    forced = _promote_cli(
        tmp_path, "--skip-compile", "--no-audit", "--allow-unsealed", "--coverage-ignore-before", "2026-01-01"
    )
    args = _operation_args(forced)
    assert args["audit"] is False and args["allow_unsealed"] is True
    assert args["coverage_ignore_before"] == "2026-01-01"


def test_cli_promote_audits_by_default_for_the_base_and_for_listed_environments(tmp_path: Path) -> None:
    _manifest(tmp_path)
    (tmp_path / "dbt_project.yml").write_text("name: p\nvars:\n  dbt_virtual:\n    base_environment: main\n    env_schemas:\n      live: analytics\n", encoding="utf-8")
    assert _operation_args(_promote_cli(tmp_path, "--skip-compile", "--to", "main"))["audit"] is True
    assert _operation_args(_promote_cli(tmp_path, "--skip-compile", "--to", "live"))["audit"] is True
    assert _operation_args(_promote_cli(tmp_path, "--skip-compile", "--to", "pr_9"))["audit"] is False
    assert _operation_args(_promote_cli(tmp_path, "--skip-compile", "--to", "live", "--no-audit"))["audit"] is False
    # Without `env_schemas` the macros list staging and prod.
    (tmp_path / "dbt_project.yml").write_text("name: p\nvars:\n  dbt_virtual:\n    base_environment: staging\n", encoding="utf-8")
    assert _operation_args(_promote_cli(tmp_path, "--skip-compile", "--to", "prod"))["audit"] is True


def test_init_env_refuses_a_persistent_environment_with_objects() -> None:
    """It promotes with no audit, lock or seal check: only an empty persistent environment may use it."""
    for env, config in (("prod", {"base_environment": "staging"}), ("staging", {"base_environment": "staging"})):
        harness = MacroTestHarness(vars_dict={"dbt_virtual": {"physical_schema": "phys", **config}})
        harness.existing_relations.add(("test_proj", "phys", "_environments"))
        harness.query_responses.append(FakeResult([("orders",)]))
        with pytest.raises(RuntimeError, match=f"Refusing to repoint '{env}'"):
            harness.call_macro("virtual_init_env", env=env)
        assert not any(q.startswith("CREATE") for q in harness.executed_queries)
