"""Build leases (`macros/lifecycle/build_leases.sql`), BigQuery dialect: a table another build is still
filling is told apart from a leftover (`docs/decisions/20261228_build_leases_per_physical_table.md`)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from dbt_virtual.cli import _run_build
from tests.test_macros_execution import MacroTestHarness

TABLE = "events__newfp"
NODE = {
    "unique_id": "model.pkg.events", "name": "events", "resource_type": "model", "database": "test_proj",
    "schema": "analytics_physical", "alias": TABLE,
    "config": {"materialized": "incremental", "virtual_env": True},
}


def _harness(adapter: str = "bigquery", **cfg) -> MacroTestHarness:
    harness = MacroTestHarness(
        adapter_type=adapter,
        vars_dict={"dbt_virtual": {"physical_schema": "analytics_physical", "environment": "pr_b", **cfg}},
    )
    harness.graph = {"nodes": {"model.pkg.events": NODE}}
    harness.existing_relations.add(("test_proj", "analytics_physical", TABLE))
    return harness


def _answers(harness: MacroTestHarness, held: list[tuple] | None, registered_after: list[tuple] | None = None) -> None:
    """Answers per query text, so the test does not depend on how many queries the macro sends."""
    state = {"leased": False}

    def run(sql: str):
        if "MERGE INTO" in sql and "table:" in sql:
            state["leased"] = True
        if "SELECT environment, owner, expires_at" in sql:
            rows = [(f"table:{TABLE}", "env:pr_b", "later")] if held is None else held
            return rows, ["environment", "owner", "expires_at"]
        if "SELECT physical_identifier, build_quality FROM" in sql and state["leased"]:
            return registered_after or [], ["physical_identifier", "build_quality"]
        return [], []

    harness.query_executor = run
    harness.existing_relations.add(("test_proj", "analytics_physical", "_locks"))


def test_a_table_leased_by_another_build_is_not_dropped() -> None:
    harness = _harness()
    _answers(harness, held=[(f"table:{TABLE}", "env:pr_a", "2026-12-28 12:00:00")])
    with pytest.raises(Exception, match="another build is creating the same physical table.*events__newfp.*env:pr_a"):
        harness.call_macro("seed_incremental_clones", model_names=["events"])
    assert not any("DROP TABLE" in q for q in harness.executed_queries)
    # It gives back what it took, and only its own leases.
    deletes = [q for q in harness.executed_queries if q.startswith("DELETE FROM")]
    assert len(deletes) == 1 and "owner = 'env:pr_b'" in deletes[0] and "LIKE 'table:%'" in deletes[0]


def test_a_lease_that_neither_build_holds_is_a_conflict() -> None:
    """The holder let go between the upsert (which then wrote nothing) and the read-back."""
    harness = _harness()
    _answers(harness, held=[])
    with pytest.raises(Exception, match="another build is creating.*held by a build that just ended"):
        harness.call_macro("seed_incremental_clones", model_names=["events"])
    assert not any("DROP TABLE" in q for q in harness.executed_queries)


def test_a_leftover_is_leased_before_it_is_dropped() -> None:
    harness = _harness()
    _answers(harness, held=None)
    harness.call_macro("seed_incremental_clones", model_names=["events"])
    queries = harness.executed_queries
    lease = next(i for i, q in enumerate(queries) if "MERGE INTO" in q and f"'table:{TABLE}'" in q)
    drop = next(i for i, q in enumerate(queries) if "DROP TABLE" in q)
    assert lease < drop


def test_a_table_registered_while_waiting_for_the_lease_is_kept() -> None:
    harness = _harness()
    _answers(harness, held=None, registered_after=[(f"analytics_physical.{TABLE}", "full")])
    harness.call_macro("seed_incremental_clones", model_names=["events"])
    assert not any("DROP TABLE" in q for q in harness.executed_queries)


@pytest.mark.parametrize("registered_first", [False, True], ids=["during the lease", "before the first read"])
@pytest.mark.parametrize("still_there", [True, False])
def test_a_registered_table_missing_from_dbts_cache_is_looked_up(registered_first: bool, still_there: bool) -> None:
    """Another build finished it after dbt listed the schema; a table that was dropped stays unknown."""
    harness = _harness()
    harness.existing_relations.discard(("test_proj", "analytics_physical", TABLE))
    harness.adapter_extras["get_columns_in_relation"] = lambda rel: ["id"] if still_there else []
    _answers(harness, held=None, registered_after=[(f"analytics_physical.{TABLE}", "full")])
    if registered_first:
        answer = harness.query_executor
        harness.query_executor = lambda sql: (
            ([(f"analytics_physical.{TABLE}", "full")], ["physical_identifier", "build_quality"])
            if "SELECT physical_identifier, build_quality FROM" in sql else answer(sql)
        )
    harness.call_macro("seed_incremental_clones", model_names=["events"])
    assert (TABLE in [r.identifier for r in harness.cache_added_relations]) is still_there


def _created(harness: MacroTestHarness) -> bool:
    return any("MERGE INTO" in q and f"'created:{TABLE}'" in q for q in harness.executed_queries)


@pytest.mark.parametrize(
    ("quality", "window", "noted", "marked"),
    [("partial", False, True, False), ("partial", True, False, False), ("full", True, False, True), ("full", False, False, False)],
)
@pytest.mark.parametrize("config", [{}, {"full_refresh": False}], ids=["", "full_refresh false"])
def test_a_registered_table_that_is_gone_is_noted_or_marked_partial(quality, window, noted, marked, config) -> None:
    harness = _harness()
    harness.graph = {"nodes": {"model.pkg.events": {**NODE, "config": {**NODE["config"], **config}}}}
    harness.existing_relations.discard(("test_proj", "analytics_physical", TABLE))
    if window:
        harness.context_extras["invocation_args_dict"] = {"vars": {"from_day": "2026-01-08"}}
    harness.query_executor = lambda sql: (
        ([(f"analytics_physical.{TABLE}", quality)], ["physical_identifier", "build_quality"])
        if "SELECT physical_identifier, build_quality FROM" in sql
        else ([(f"table:{TABLE}", "env:pr_b", "later")], ["environment", "owner", "expires_at"])
        if "SELECT environment, owner, expires_at" in sql else ([], [])
    )
    harness.call_macro("seed_incremental_clones", model_names=["events"])
    assert _created(harness) is noted
    updates = [q for q in harness.executed_queries if "SET build_quality = 'partial'" in q]
    assert [q.split(" SET ")[0].split(".")[-1].strip('`"') for q in updates] == (["_environments", "_releases"] if marked else [])
    assert all(f"'analytics_physical.{TABLE}'" in q for q in updates)


@pytest.mark.parametrize(("status", "dropped"), [("error", True), ("skipped", True), (None, True), ("success", False), ("partial success", False)])
def test_a_table_this_run_created_is_dropped_when_its_model_did_not_finish(status, dropped) -> None:
    harness = _harness()
    harness.existing_relations.add(("test_proj", "analytics_physical", "_locks"))
    harness.query_executor = lambda sql: (
        ([(f"created:{TABLE}",)], ["environment"]) if "LIKE 'created:%'" in sql else ([], [])
    )
    results = [] if status is None else [SimpleNamespace(status=status, node=NODE)]
    harness.call_macro("drop_unfinished_tables", [NODE], results)
    assert any("DROP TABLE" in q and TABLE in q for q in harness.executed_queries) is dropped


def test_without_leases_the_notes_are_deleted_and_the_unfinished_table_stays() -> None:
    harness = _harness(build_lease_minutes=0)
    harness.existing_relations.add(("test_proj", "analytics_physical", "_locks"))
    harness.query_executor = lambda sql: ([(f"created:{TABLE}",)], ["environment"]) if "LIKE 'created:%'" in sql else ([], [])
    harness.call_macro("drop_unfinished_tables", [NODE], [SimpleNamespace(status="error", node=NODE)])
    assert not any("DROP TABLE" in q for q in harness.executed_queries)
    harness.call_macro("release_build_leases", [NODE])
    assert any(q.startswith("DELETE FROM") and "OR owner = " in q for q in harness.executed_queries)


def test_a_table_seeded_earlier_in_the_same_build_is_not_leased_again() -> None:
    harness = _harness()
    harness.vars_dict["_dbt_virtual_seeded"] = ["events"]
    _answers(harness, held=None)
    harness.call_macro("seed_incremental_clones", model_names=["events"])
    assert not any("table:" in q or "DROP TABLE" in q for q in harness.executed_queries)


def test_zero_minutes_turns_the_leases_off() -> None:
    harness = _harness(build_lease_minutes=0)
    _answers(harness, held=[(f"table:{TABLE}", "env:pr_a", "2026-12-28 12:00:00")])
    harness.call_macro("seed_incremental_clones", model_names=["events"])
    assert not any("table:" in q for q in harness.executed_queries)


@pytest.mark.parametrize("adapter", ["bigquery", "snowflake", "databricks", "duckdb", "postgres"])
def test_many_tables_are_leased_in_one_statement(adapter: str) -> None:
    sql = _harness(adapter).call_macro("lock_upsert_sql", "x._locks", ["table:a", "table:b"], "env:pr_b", 30)
    assert "'table:a'" in sql and "'table:b'" in sql
    if adapter in ("duckdb", "postgres"):
        assert sql.count("INSERT INTO") == 1 and "ON CONFLICT (environment)" in sql
        assert "l.owner = EXCLUDED.owner OR l.expires_at <= EXCLUDED.acquired_at" in sql
    else:
        assert sql.count("MERGE INTO") == 1 and sql.count("UNION ALL") == 1
        assert "t.owner = s.owner OR t.expires_at <= s.acquired_at" in sql


def test_leases_are_released_after_the_registry_rows_are_written() -> None:
    harness = _harness(environment="pr_b", registry_write_mode="batch")
    harness.existing_relations.add(("test_proj", "analytics_physical", "_locks"))
    node = {**NODE, "compiled_code": "select 1"}
    # `skipped` has no result: dbt leaves out what `--fail-fast` never started.
    skipped = {**NODE, "unique_id": "model.pkg.skipped", "name": "skipped", "schema": "analytics_physical"}
    harness.graph = {"nodes": {"model.pkg.events": node, "model.pkg.skipped": skipped}}
    harness.call_macro("flush_registry", [type("R", (), {"node": node, "status": "success"})()])
    queries = harness.executed_queries
    pointer = max(i for i, q in enumerate(queries) if "_environments" in q)
    release = next(i for i, q in enumerate(queries) if q.startswith("DELETE FROM") and "_locks" in q)
    assert pointer < release and "owner = 'env:pr_b'" in queries[release]


def test_drop_env_removes_the_leases_of_a_killed_build() -> None:
    harness = _harness(env_schemas={"prod": "analytics"})
    harness.existing_relations.add(("test_proj", "analytics_physical", "_locks"))
    harness.call_macro("virtual_drop_env", "pr_a")
    assert any("_locks" in q and "owner = 'env:pr_a'" in q and "LIKE 'table:%'" in q for q in harness.executed_queries)


def test_a_run_that_built_nothing_still_releases_its_leases() -> None:
    harness = _harness(registry_write_mode="batch")
    harness.existing_relations.add(("test_proj", "analytics_physical", "_locks"))
    harness.call_macro("flush_registry", [])
    assert any(q.startswith("DELETE FROM") and "owner = 'env:pr_b'" in q for q in harness.executed_queries)


@pytest.mark.parametrize(("rc", "released"), [(0, False), (1, False), (2, True)])
def test_the_cli_releases_the_leases_when_dbt_stops_before_on_run_end(tmp_path, rc: int, released: bool) -> None:
    calls: list[list[str]] = []

    def fake(args: list[str], _dir) -> int:
        calls.append(args)
        return rc if args[0] == "build" else 0

    with patch("dbt_virtual.cli._run_dbt", side_effect=fake):
        assert _run_build(["build"], tmp_path, target="ci", env="pr_b", dbt_vars={}) == rc
    ops = [c for c in calls if "virtual_release_build_leases" in c]
    assert bool(ops) is released
    assert not released or (ops[0][ops[0].index("--target") + 1] == "ci" and '{"env": "pr_b"}' in ops[0])


def test_a_conflict_stops_run_start_before_any_view_moves() -> None:
    harness = _harness()
    harness.vars_dict["_dbt_virtual_reuse"] = {"other": "fp1"}
    harness.vars_dict["_dbt_virtual_seeded"] = []
    _answers(harness, held=[(f"table:{TABLE}", "env:pr_a", "later")])
    with pytest.raises(Exception, match="another build is creating"):
        harness.call_macro("run_start")
    assert not any("VIEW" in q or "INTO `test_proj`.`analytics_physical`.`_environments`" in q
                   for q in harness.executed_queries)  # fmt: skip


@pytest.mark.parametrize(("quality", "clones"), [("full", 1), (None, 1), ("partial", 0)])
def test_a_partial_base_table_is_leased_but_not_cloned(quality: str | None, clones: int) -> None:
    """The plan makes such a model FULL_BUILD; the seeding hook sees every selected incremental."""
    harness = _harness()
    harness.existing_relations.discard(("test_proj", "analytics_physical", TABLE))
    harness.existing_relations.add(("test_proj", "analytics_physical", "events__basefp"))
    _answers(harness, held=None)
    answer = harness.query_executor
    base = [("events", "analytics_physical.events__basefp", "basefp", quality)]
    harness.query_executor = lambda sql: (
        (base, ["model_name", "physical_identifier", "fingerprint", "build_quality"])
        if "SELECT model_name, physical_identifier, fingerprint" in sql else answer(sql)
    )
    harness.vars_dict["_dbt_virtual_seeded"] = []
    harness.call_macro("run_start")
    assert sum("CLONE" in q for q in harness.executed_queries) == clones
    assert any("MERGE INTO" in q and f"'table:{TABLE}'" in q for q in harness.executed_queries)

    # The project's own seeding hook runs next: nothing is left to lease or clone.
    sent = len(harness.executed_queries)
    harness.call_macro("seed_incremental_clones")
    assert len(harness.executed_queries) == sent


@pytest.mark.parametrize(("status", "again"), [("error", True), ("skipped", True), ("success", False), ("partial success", False)])
def test_on_run_end_leaves_the_failed_incrementals_for_dbt_retry(status: str, again: bool) -> None:
    """`dbt retry` starts from the vars dbt saves after on-run-end, and by then the leases are gone."""
    harness = _harness()
    harness.vars_dict["_dbt_virtual_seeded"] = ["events"]
    harness.vars_dict["_dbt_virtual_retry"] = []
    _answers(harness, held=None)
    harness.call_macro("flush_registry", [type("R", (), {"node": NODE, "status": status})()])
    assert harness.vars_dict["_dbt_virtual_seeded"] == []
    assert harness.vars_dict["_dbt_virtual_retry"] == (["events"] if again else [])
