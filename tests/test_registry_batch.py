"""Batched registry writes (`flush_registry`) and the two-invocation `dbt-virtual build`.

Harness tests render the macros against a mocked dbt runtime; `test_dbt_duckdb_batched_registry.py`
runs the same behavior through real dbt-core + dbt-duckdb with several threads.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from test_cli_and_macros import _sample_manifest
from test_macros_execution import MacroTestHarness

from dbt_virtual.cli import main

CFG = {
    "physical_schema": "analytics_physical",
    "env_schemas": {"staging": "analytics_staging", "prod": "analytics"},
}
HOOK_NODE = {
    "operation.pkg.pkg-on-run-end-0": {
        "resource_type": "operation",
        "raw_code": "{{ dbt_virtual.flush_registry(results) }}",
    }
}


def _model(name: str, fp: str, mat: str = "table", status: str = "success", **cfg):
    return SimpleNamespace(
        status=status,
        node={
            "name": name,
            "alias": f"{name}__{fp}" if mat in ("table", "incremental") else name,
            "schema": "analytics_physical" if mat in ("table", "incremental") else "analytics_staging",
            "database": "test_proj",
            "resource_type": "model",
            "config": {"materialized": mat, "virtual_env": True, **cfg},
            "compiled_code": "SELECT 1",
        },
    )


def _harness(adapter_type: str = "bigquery", **extra_vars) -> MacroTestHarness:
    harness = MacroTestHarness(
        adapter_type=adapter_type,
        vars_dict={
            "dbt_virtual": dict(CFG, **extra_vars.pop("cfg", {})),
            "_dbt_virtual_release": "r1",
            "_dbt_virtual_start": "2026-10-01",
            "_dbt_virtual_end": "2026-10-27",
            **extra_vars,
        },
    )
    harness.graph = {"nodes": dict(HOOK_NODE)}
    harness.flags = SimpleNamespace(FULL_REFRESH=False, WHICH="build")
    return harness


def _results() -> list[SimpleNamespace]:
    results = [_model(f"m{i}", f"fp{i:010d}") for i in range(5)]
    results.append(_model("broken", "fpbroken00000", status="error"))
    results.append(
        _model("tvf", "x", mat="table_function", parameters="n INT64", returns="TABLE<a INT64>")
    )
    return results


def test_flush_registry_writes_all_successful_nodes_in_one_merge() -> None:
    harness = _harness()
    harness.call_macro("flush_registry", _results())

    queries = harness.executed_queries
    merges = [q for q in queries if q.startswith("MERGE")]
    assert len(merges) == 1
    # Six successful objects (5 tables + 1 routine) in one MERGE; the failed model is not in it.
    assert merges[0].count("SELECT\n") == 6
    assert merges[0].count("UNION ALL") == 5
    assert "'broken'" not in "\n".join(queries)

    inserts = [q for q in queries if q.startswith("INSERT INTO")]
    releases = [q for q in inserts if "_releases" in q]
    intervals = [q for q in inserts if "_intervals" in q]
    assert len(releases) == 1 and len(intervals) == 1
    assert releases[0].count("'candidate'") == 6
    assert "__DBT_VIRTUAL_ENV_SCHEMA__" in releases[0]  # the routine DDL template
    assert "CREATE OR REPLACE TABLE FUNCTION" in releases[0]
    # Intervals are recorded for tables only.
    assert intervals[0].count("'2026-10-01'") == 5
    # SELECT (was the release promoted), two UPDATEs (every earlier row of these tables is partial now), MERGE (with build_quality), UPDATE (other versions leave the release),
    # DELETE (idempotency), INSERT releases, INSERT intervals. `--start` makes tables and
    # routines `partial` without reading what already existed.
    assert len(queries) == 8
    assert merges[0].count("'partial'") == 6 and "'full'" not in merges[0]


def test_flush_registry_default_adapter_uses_one_delete_and_one_insert() -> None:
    harness = _harness(adapter_type="duckdb")
    harness.call_macro("flush_registry", _results())

    env_stmts = [q for q in harness.executed_queries if "_environments" in q and not q.startswith("UPDATE")]
    assert len(env_stmts) == 1  # one MERGE for all nodes (DuckDB), build_quality included
    assert env_stmts[0].startswith("MERGE INTO")
    assert env_stmts[0].count("AS model_name") == 6 and "'tvf'" in env_stmts[0]
    assert env_stmts[0].count("CURRENT_TIMESTAMP") == 6


def test_flush_registry_is_a_noop_for_per_model_mode_and_compile() -> None:
    per_model = _harness(cfg={"registry_write_mode": "per_model"})
    per_model.call_macro("flush_registry", _results())
    # Only the check that the release was not promoted.
    assert [q for q in per_model.executed_queries if not q.startswith("SELECT DISTINCT model_name, fingerprint, status, source_environment")] == []

    compile_run = _harness()
    compile_run.flags = SimpleNamespace(FULL_REFRESH=False, WHICH="compile")
    compile_run.call_macro("flush_registry", _results())
    assert compile_run.executed_queries == []


def test_flush_registry_completes_and_seals_the_release_in_both_modes() -> None:
    for mode in ("batch", "per_model"):
        for failed in (None, "error", "partial success"):
            harness = _harness(cfg={"registry_write_mode": mode}, _dbt_virtual_snapshot=True)
            harness.call_macro("flush_registry", [r for r in _results() if r.status == "success"] + ([_model("m9", "fp9", status=failed)] if failed else []))
            seals = [q for q in harness.executed_queries if "SET sealed_at" in q]
            assert len(seals) == 1, (mode, failed)
            # A failed rebuild takes back the seal of the earlier build, in its own environment only.
            assert ("sealed_at = NULL" in seals[0] and "source_environment = 'staging'" in seals[0]) is bool(failed)
            # The post-hooks wrote the rows in `per_model` mode: they are not written again.
            assert any(q.startswith("MERGE") for q in harness.executed_queries) is (mode == "batch")


def test_flush_registry_moves_other_versions_out_of_the_release() -> None:
    for adapter_type in ("bigquery", "duckdb"):
        harness = _harness(adapter_type, _dbt_virtual_fps={"a": "fp2", "b": "fp3"})
        harness.call_macro("flush_registry", [_model("a", "fp2"), _model("b", "fp3")])
        queries = harness.executed_queries
        moved = next(q for q in queries if "release_id = 'r1:superseded'" in q)
        assert "status IN ('candidate', 'expired') AND ((model_name = 'a' AND fingerprint != 'fp2') OR (model_name = 'b' AND fingerprint != 'fp3'))" in moved
        # First: the `DELETE` does not look at the version.
        assert queries.index(moved) < next(i for i, q in enumerate(queries) if q.startswith("DELETE") and "_releases" in q)


READ_RELEASE = "SELECT DISTINCT model_name, fingerprint, status, source_environment"


def _promoted(harness: MacroTestHarness, promoted: list[tuple], candidates: list[tuple] = ()) -> None:
    rows = [(*r, "promoted", "staging") for r in promoted] + [(*r, "candidate", "staging") for r in candidates]
    harness.query_executor = lambda sql: (rows if READ_RELEASE in sql else [], None)


@pytest.mark.parametrize("hook", ["run_start", "seed_incremental_clones"])  # the second one is listed by the project
def test_a_build_does_not_change_the_versions_of_a_promoted_release(hook: str) -> None:
    def start(selected: list[str] | None, release: str = "r1", snapshot: bool = True) -> list[str]:
        extra = {} if selected is None else {"_dbt_virtual_selected": selected}
        harness = _harness(
            _dbt_virtual_release=release, _dbt_virtual_snapshot=snapshot, _dbt_virtual_fps={"a": "a2", "b": "b1", "c": "c1"}, **extra
        )
        _promoted(harness, [("a", "a1"), ("b", "b1")])
        harness.call_macro(hook)
        return [q for q in harness.executed_queries if READ_RELEASE in q]

    # `a` has another version, and the release does not have `c`.
    for selected, missing in ((None, "a, c"), (["a", "b"], "a"), (["b", "c"], "c")):
        with pytest.raises(RuntimeError, match=rf"release r1 was already promoted, without the current version of {missing}\."):
            start(selected)
    assert len(start(["b"])) == 1
    assert start(None, release="") == []
    assert len(start(None, snapshot=False)) == 1  # by hand: read for the check at the end


@pytest.mark.parametrize("mode", ["batch", "per_model"])
@pytest.mark.parametrize("failed", [None, "a", "b", "not_virtual"])
def test_a_release_promoted_during_the_build_keeps_its_versions(mode: str, failed: str | None) -> None:
    fps = {"a": "a2", "b": "b1", "c": "c1"}
    harness = _harness(cfg={"registry_write_mode": mode}, _dbt_virtual_snapshot=True, _dbt_virtual_fps=fps)
    _promoted(harness, [("a", "a1"), ("b", "b1")], list(fps.items()) if mode == "per_model" else [])
    results = [_model(name, fp) for name, fp in fps.items()]
    if failed:  # `a`, `b`: their test failed
        harness.graph["nodes"][f"model.p.{failed}"] = {"name": failed, "resource_type": "model"}
        node = {"name": "t", "resource_type": "test", "depends_on": {"nodes": [f"model.p.{failed}"]}}
        results.append(SimpleNamespace(status="fail", node=node))
    with pytest.raises(RuntimeError, match=r"release r1 is promoted, without the versions this run built of a, c\."):
        harness.call_macro("flush_registry", results)
    queries = harness.executed_queries
    left = "status IN ('candidate', 'failed') AND ((model_name = 'a' AND fingerprint = 'a2') OR (model_name = 'c' AND fingerprint = 'c1'))"
    moved = [q for q in queries if left in q]
    assert len(moved) == 1 and "release_id = 'r1:superseded'" in moved[0]
    assert not any("SET sealed_at = CURRENT" in q for q in queries)
    # The failure of a version that left the release does not touch what it was sealed with.
    assert any("SET sealed_at = NULL" in q for q in queries) == (failed == "b")
    marks = [q for q in queries if "SET status = 'failed'" in q]
    assert len(marks) == (failed in ("a", "b"))
    if failed == "a":  # marked first, so it keeps the mark where it goes
        assert "model_name = 'a' AND fingerprint = 'a2'" in marks[0] and queries.index(marks[0]) < queries.index(moved[0])
    if failed is None:  # what a failed build of another release marked passed now
        assert any("AND status = 'failed' AND ((model_name = 'a'" in q for q in queries)


def test_a_bare_build_adds_no_version_to_a_promoted_release() -> None:
    harness = _harness()  # no `_dbt_virtual_fps`: the version is the one in the row, however it was computed
    _promoted(harness, [("v", "v1")], [("v", "v2")])  # the post-hook of a view has written its row
    with pytest.raises(RuntimeError, match=r"release r1 is promoted, without the versions this run built of t, v\."):
        harness.call_macro("flush_registry", [_model("v", "v2", mat="view"), _model("t", "t1")])
    moved = next(q for q in harness.executed_queries if "'r1:superseded'" in q)
    inserted = next(q for q in harness.executed_queries if q.startswith("INSERT INTO") and "_releases" in q)
    versions = re.findall(r"model_name = '(\w+)' AND fingerprint = '(\w+)'", moved)
    assert [n for n, _ in versions] == ["t", "v"] and versions[1] == ("v", "v2") and f"'{versions[0][1]}'" in inserted


@pytest.mark.parametrize("built", [[("us", "u1")], [("us", "u2"), ("new", "n1")]])
def test_a_release_promoted_in_one_location_only(built: list[tuple[str, str]]) -> None:
    """`virtual_promote` goes through one location after the other: US still has only candidates."""
    harness = _harness(cfg={"physical_schemas_by_location": {"EU": "phys_eu", "US": "phys_us"}, "registry_write_mode": "per_model"})
    rows = {"phys_eu": [("eu", "e1", "promoted", "staging")], "phys_us": [("us", "u1", "candidate", "staging")]}
    harness.query_executor = lambda sql: (next((r for s, r in rows.items() if READ_RELEASE in sql and s in sql), []), None)
    harness.call_macro("stop_if_promoted")
    rows["phys_us"] = [*rows["phys_us"], *((n, fp, "candidate", "staging") for n, fp in built)]  # the post-hooks
    release = harness.call_macro("added_to_promoted_release", "r1", "staging", [])
    assert release["promoted"] and [tuple(v) for v in release["added"]] == [v for v in built if v != ("us", "u1")]


def test_batch_mode_keeps_the_other_versions_of_a_promoted_release() -> None:
    harness = _harness(_dbt_virtual_fps={"a": "a2"})
    _promoted(harness, [("b", "b1")], [("a", "a1")])  # `a` in a location that the promotion has not reached
    with pytest.raises(RuntimeError, match="without the versions this run built of a"):
        harness.call_macro("flush_registry", [_model("a", "a2")])
    touched = [q for q in harness.executed_queries if "_releases" in q and q.startswith(("DELETE", "UPDATE")) and "model_name" in q]
    assert touched and not any("fingerprint != " in q or "model_name IN" in q for q in touched)


def test_a_failed_build_marks_the_versions_that_failed() -> None:
    fps = {f"m{i}": f"fp{i}" for i in range(4)}
    harness = _harness(_dbt_virtual_snapshot=True, _dbt_virtual_failed=["earlier"], _dbt_virtual_fps=fps)
    harness.graph["nodes"].update({f"model.p.m{i}": {"name": f"m{i}", "resource_type": "model"} for i in range(4)})

    def failed_test(*parents: str) -> SimpleNamespace:
        node = {"name": "t", "resource_type": "test", "depends_on": {"nodes": [f"model.p.{p}" for p in parents]}}
        return SimpleNamespace(status="fail", node=node)

    built = _model("m0", "fp0")
    built.node["unique_id"] = "model.p.m0"
    # m1 was not built by this run: the test it shares with m0 says nothing about it.
    harness.call_macro("flush_registry", [built, failed_test("m0", "m1"), failed_test("m2"), _model("m3", "fp3", status="error")])
    marks = [q for q in harness.executed_queries if "SET status = 'failed'" in q]
    assert len(marks) == 1 and "source_environment = 'staging' AND status = 'candidate'" in marks[0]
    assert [n for n in fps if f"(model_name = '{n}' AND fingerprint = '{fps[n]}')" in marks[0]] == ["m0", "m2", "m3"]
    assert harness.vars_dict["_dbt_virtual_failed"] == ["earlier", "m0", "m2", "m3"]


def test_a_failed_build_clears_what_it_built_and_tested() -> None:
    fps = {n: f"fp_{n}" for n in ("passed", "skipped_test", "broken", "reused")}
    harness = _harness(_dbt_virtual_snapshot=True, _dbt_virtual_failed=[], _dbt_virtual_fps=fps)
    nodes = {f"model.p.{n}": {"name": n, "resource_type": "model", "unique_id": f"model.p.{n}"} for n in fps}
    for test, parents in {"t_passed": ["passed"], "t_skipped": ["skipped_test"], "t_shared": ["broken", "reused"]}.items():
        depends_on = {"nodes": [f"model.p.{p}" for p in parents]}
        nodes[f"test.p.{test}"] = {"name": test, "resource_type": "test", "unique_id": f"test.p.{test}", "depends_on": depends_on}
    harness.graph["nodes"].update(nodes)

    def run(**statuses: str) -> list[str]:
        harness.executed_queries.clear()
        harness.vars_dict["_dbt_virtual_fps"] = fps
        harness.graph.pop("_dbt_virtual_this_run", None)
        found = {uid.split(".")[-1]: node for uid, node in nodes.items()}
        harness.call_macro("flush_registry_rows", [SimpleNamespace(status=s, node=found[n]) for n, s in statuses.items()])
        return harness.executed_queries

    def named(queries: list[str], marker: str) -> list[str]:
        return [n for n in fps if any(marker in q and f"model_name = '{n}' AND" in q for q in queries)]

    built = {"passed": "success", "skipped_test": "success", "broken": "success"}
    queries = run(**built, t_passed="pass", t_skipped="skipped", t_shared="fail")
    assert named(queries, "SET status = 'failed'") == ["broken"]
    assert named(queries, "SET status = CASE") == ["passed"]
    # `dbt retry` of only the test: `reused` was not built by either run.
    assert named(run(t_shared="fail"), "SET status = 'failed'") == ["broken"]
    # The retry passes: everything that failed earlier is cleared.
    assert named(run(t_shared="pass"), "SET status = CASE") == ["broken"]


def _sync_sql(harness: MacroTestHarness) -> str:
    from test_macros_execution import FakeRelation

    harness.model = {
        "name": "orders_metrics",
        "resource_type": "model",
        "config": {"materialized": "table", "virtual_env": True},
    }
    harness.this = FakeRelation("test_proj", "analytics_physical", "orders_metrics__fp1111222233")
    return harness.call_macro("sync_env_view")


def test_sync_env_view_only_creates_the_view_in_batch_mode() -> None:
    sql = _sync_sql(_harness())
    assert "CREATE OR REPLACE VIEW" in sql
    for forbidden in ("MERGE", "INSERT INTO", "DELETE FROM"):
        assert forbidden not in sql


def test_sync_env_view_per_model_mode_is_unchanged() -> None:
    sql = _sync_sql(_harness(cfg={"registry_write_mode": "per_model"}))
    assert "MERGE `test_proj`.`analytics_physical`._environments" in sql
    assert "INSERT INTO `test_proj`.`analytics_physical`._releases" in sql
    assert "INSERT INTO `test_proj`.`analytics_physical`._intervals" in sql


def test_batch_mode_without_the_on_run_end_hook_warns_and_writes_per_model() -> None:
    harness = _harness()
    harness.graph = {"nodes": {}}
    sql = _sync_sql(harness)
    assert "MERGE `test_proj`.`analytics_physical`._environments" in sql
    assert any("flush_registry" in line and "WARNING" in line for line in harness.logs)


def test_routine_registration_is_deferred_to_flush_in_batch_mode() -> None:
    from test_macros_execution import FakeRelation

    node = {
        "name": "tvf",
        "config": {"materialized": "table_function", "virtual_env": True},
    }
    rel = FakeRelation("test_proj", "analytics_staging", "tvf", "external")
    batch = _harness().call_macro("register_routine_deployment", node, rel, "table_function", "SELECT 1")
    assert not batch
    explicit = _harness().call_macro(
        "register_routine_deployment", node, rel, "table_function", "SELECT 1", ddl="CREATE FUNCTION x"
    )
    assert "MERGE" in explicit  # an explicit DDL cannot be recomputed in on-run-end
    per_model = _harness(cfg={"registry_write_mode": "per_model"}).call_macro(
        "register_routine_deployment", node, rel, "table_function", "SELECT 1"
    )
    assert "MERGE" in per_model


def _build_cmds(tmp_path: Path, argv: list[str], state: dict | None) -> list[list[str]]:
    target_dir = tmp_path / "target"
    target_dir.mkdir(parents=True, exist_ok=True)
    (target_dir / "manifest.json").write_text(json.dumps(_sample_manifest()), encoding="utf-8")
    args = ["--project-dir", str(tmp_path), "build", "--env", "staging", *argv]
    if state is not None:
        state_file = tmp_path / "state.json"
        state_file.write_text(json.dumps(state), encoding="utf-8")
        args += ["--state-file", str(state_file)]
    recorded: list[list[str]] = []

    def fake_run_dbt(cmd: list[str], project_dir: Path) -> int:
        recorded.append(cmd)
        return 0

    with patch("dbt_virtual.cli._run_dbt", side_effect=fake_run_dbt):
        assert main(args) == 0
    return recorded


def _vars(cmd: list[str]) -> dict:
    return json.loads(cmd[cmd.index("--vars") + 1])


def test_cli_build_is_compile_plus_one_build_with_hook_payloads(tmp_path: Path) -> None:
    from dbt_virtual.fingerprint import compute_manifest_fingerprints

    fps = compute_manifest_fingerprints(_sample_manifest())
    reuse_fp = fps["model.pkg.orders_metrics"].fingerprint
    cmds = _build_cmds(tmp_path, ["--release", "r1"], {"env_state": {"orders_metrics": reuse_fp}})
    # Before the change: compile, run-operation (reuse), build, run-operation (snapshot).
    assert [c[0] for c in cmds] == ["compile", "build"]
    build_vars = _vars(cmds[1])
    assert build_vars["_dbt_virtual_reuse"] == {"orders_metrics": reuse_fp}
    assert build_vars["_dbt_virtual_seeded"] == []
    assert build_vars["_dbt_virtual_snapshot"] is True
    assert build_vars["_dbt_virtual_release"] == "r1"

    seed_cmds = _build_cmds(
        tmp_path / "seed", ["--release", "r1"], {"base_env_state": {"orders_metrics": "old000111222"}}
    )
    # Before the change: compile, run-operation (seed), build, run-operation (snapshot).
    assert [c[0] for c in seed_cmds] == ["compile", "build"]
    assert _vars(seed_cmds[1])["_dbt_virtual_seeded"] == []


def test_cli_build_without_release_or_reuse_passes_no_hook_payloads(tmp_path: Path) -> None:
    cmds = _build_cmds(tmp_path, [], None)
    assert [c[0] for c in cmds] == ["compile", "build"]
    build_vars = _vars(cmds[1])
    assert not {"_dbt_virtual_reuse", "_dbt_virtual_snapshot"} & set(build_vars)


def test_cli_build_with_nothing_to_build_uses_one_run_operation(tmp_path: Path) -> None:
    from dbt_virtual.fingerprint import compute_manifest_fingerprints

    fps = compute_manifest_fingerprints(_sample_manifest())
    state = {"env_state": {fp.name: fp.fingerprint for fp in fps.values()}}
    cmds = _build_cmds(tmp_path, ["--release", "r1"], state)
    assert [c[:2] for c in cmds] == [["compile", "--target"], ["run-operation", "virtual_finalize_plan"]]
    op_args = json.loads(cmds[1][cmds[1].index("--args") + 1])
    assert op_args["release_id"] == "r1" and op_args["snapshot"] is True
    assert set(op_args["reuse"]) == {"orders_metrics"}  # routines are never rebuilt or re-pointed
