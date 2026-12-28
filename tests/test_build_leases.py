"""Build leases (`macros/lifecycle/build_leases.sql`), BigQuery dialect: a table another build is still
filling is told apart from a leftover (`docs/decisions/20261228_build_leases_per_physical_table.md`)."""

from __future__ import annotations

import pytest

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


def _answers(harness: MacroTestHarness, held: list[tuple], registered_after: list[tuple] | None = None) -> None:
    """Answers per query text, so the test does not depend on how many queries the macro sends."""
    state = {"leased": False}

    def run(sql: str):
        if "MERGE INTO" in sql and "table:" in sql:
            state["leased"] = True
        if "owner <>" in sql:
            return held, ["environment", "owner", "expires_at"]
        if "SELECT DISTINCT physical_identifier" in sql and state["leased"]:
            return registered_after or [], ["physical_identifier"]
        return [], []

    harness.query_executor = run


def test_a_table_leased_by_another_build_is_not_dropped() -> None:
    harness = _harness()
    _answers(harness, held=[(f"table:{TABLE}", "env:pr_a", "2026-12-28 12:00:00")])
    with pytest.raises(Exception, match="another build is creating the same physical table.*events__newfp.*env:pr_a"):
        harness.call_macro("seed_incremental_clones", model_names=["events"])
    assert not any("DROP TABLE" in q for q in harness.executed_queries)
    # It gives back what it took, and only its own leases.
    deletes = [q for q in harness.executed_queries if q.startswith("DELETE FROM")]
    assert len(deletes) == 1 and "owner = 'env:pr_b'" in deletes[0] and f"'table:{TABLE}'" in deletes[0]


def test_a_leftover_is_leased_before_it_is_dropped() -> None:
    harness = _harness()
    _answers(harness, held=[])
    harness.call_macro("seed_incremental_clones", model_names=["events"])
    queries = harness.executed_queries
    lease = next(i for i, q in enumerate(queries) if "MERGE INTO" in q and f"'table:{TABLE}'" in q)
    drop = next(i for i, q in enumerate(queries) if "DROP TABLE" in q)
    assert lease < drop


def test_a_table_registered_while_waiting_for_the_lease_is_kept() -> None:
    harness = _harness()
    _answers(harness, held=[], registered_after=[(f"analytics_physical.{TABLE}",)])
    harness.call_macro("seed_incremental_clones", model_names=["events"])
    assert not any("DROP TABLE" in q for q in harness.executed_queries)


def test_a_table_finished_after_dbt_cached_the_schema_is_added_to_the_cache() -> None:
    harness = _harness()
    harness.existing_relations.discard(("test_proj", "analytics_physical", TABLE))
    _answers(harness, held=[], registered_after=[(f"analytics_physical.{TABLE}",)])
    harness.call_macro("seed_incremental_clones", model_names=["events"])
    assert TABLE in [r.identifier for r in harness.cache_added_relations]


def test_zero_minutes_turns_the_leases_off() -> None:
    harness = _harness(build_lease_minutes=0)
    _answers(harness, held=[(f"table:{TABLE}", "env:pr_a", "2026-12-28 12:00:00")])
    harness.call_macro("seed_incremental_clones", model_names=["events"])
    assert not any("table:" in q for q in harness.executed_queries)


@pytest.mark.parametrize("adapter", ["bigquery", "snowflake", "databricks", "duckdb", "postgres"])
def test_many_tables_are_leased_in_one_statement(adapter: str) -> None:
    sql = _harness(adapter).call_macro("build_lease_upsert_sql", "x._locks", ["table:a", "table:b"], "env:pr_b", 30)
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
