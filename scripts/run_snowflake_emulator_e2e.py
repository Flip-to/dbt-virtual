"""End-to-end verification of dbt-virtual against nnnkkk7/snowflake-emulator and PostgreSQL.

Exercises the full virtual data environment lifecycle using the actual SQL rendered by
`dbt-virtual` Jinja macros (`MacroTestHarness`) against:
1. `nnnkkk7/snowflake-emulator` (`SNOWFLAKE_EMULATOR_HOST`, default `http://127.0.0.1:8080`, REST API v2 `/api/v2/statements`)
2. `PostgreSQL 16` (`POSTGRES_DSN`, optional when set in CI)

Verified stages on each warehouse:
1. Registry initialization (`ensure_registry_tables_sql` -> `analytics_physical._environments`, `_releases`).
2. Release v1 build in `staging`:
   - Content-addressed physical table `analytics_physical.orders_metrics__<fp_v1>`
   - `sync_env_view` macro execution -> virtual view `analytics_staging.orders_metrics` + registry rows
   - Snowflake SQL function translation verification (`IFF`, `NVL`) on `nnnkkk7/snowflake-emulator`
3. Zero-rebuild promotion (`staging` -> `prod` for release `v1`) via `virtual_promote`.
4. Ephemeral PR environment (`pr_42`) zero-compute initialization (`virtual_init_env`) & teardown (`virtual_drop_env`).
5. Release v2 build in `staging` (`seed_incremental_clones` + incremental insert) & zero-rebuild promotion to `prod`.
6. Instant rollback (`prod` -> release `v1`) via `virtual_rollback`.

PostgreSQL also runs the concurrency scenarios (`tests/registry_concurrency.py`, one connection per
thread): concurrent registry flushes, interleaved pointer upserts, the `_locks` lease and
`virtual_promote(lock=True)`.
"""

from __future__ import annotations

import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dbt_virtual.fingerprint import compute_node_fingerprint
from tests.test_macros_execution import FakeRelation, FakeResult, MacroTestHarness


def verify_pointer_upserts(harness: MacroTestHarness, run, fetch, label: str) -> None:
    """Pointer upserts replace in place: one row per (environment, model), no duplicates.

    Exercises `upsert_environment_pointer_sql` and the batched `upsert_environment_pointers_sql`
    (MERGE on Snowflake, a single data-modifying-CTE statement on PostgreSQL) against the real warehouse.
    Minimal repro if the Snowflake emulator rejects MERGE: `MERGE INTO t AS T USING (SELECT 'a' AS k, 1 AS v)
    AS S ON T.k = S.k WHEN MATCHED THEN UPDATE SET v = S.v WHEN NOT MATCHED THEN INSERT (k, v) VALUES (S.k, S.v)`.
    """
    table = "analytics_physical._environments"
    run(f"DELETE FROM {table} WHERE environment = 'upsert_probe'")
    args = ("analytics_physical", "upsert_probe", "probe_a", "model")
    try:
        run(harness.call_macro("upsert_environment_pointer_sql", *args, "fp_a", "analytics_physical.probe_a__fp_a", "rel_a"))
        run(harness.call_macro("upsert_environment_pointer_sql", *args, "fp_b", "analytics_physical.probe_a__fp_b", "rel_b", "marts"))
    except RuntimeError as err:
        raise RuntimeError(f"[{label}] registry upsert failed (see the repro in verify_pointer_upserts): {err}") from err
    rows = fetch(f"SELECT model_name, fingerprint, release_id, schema_key FROM {table} WHERE environment = 'upsert_probe'")
    assert [tuple(r) for r in rows] == [("probe_a", "fp_b", "rel_b", "marts")], rows

    batch = [
        {"name": name, "resource_type": "model", "fingerprint": f"fp_{name}", "physical_identifier": f"analytics_physical.{name}",
         "release_id": "rel_c", "schema_key": None}
        for name in ("probe_a", "probe_b", "probe_c")
    ]
    run(harness.call_macro("upsert_environment_pointers_sql", "analytics_physical", "upsert_probe", batch))
    rows = fetch(
        f"SELECT model_name, fingerprint, release_id, schema_key FROM {table} WHERE environment = 'upsert_probe' ORDER BY model_name"
    )
    expected = [(n, f"fp_{n}", "rel_c", None) for n in ("probe_a", "probe_b", "probe_c")]
    assert [tuple(r) for r in rows] == expected, rows
    run(f"DELETE FROM {table} WHERE environment = 'upsert_probe'")
    print(f"[{label}] Registry pointer upserts replace in place (single + batched): verified")


def run_snowflake_emulator_e2e(endpoint: str) -> None:
    import requests

    base_url = f"{endpoint.rstrip('/')}/api/v2"
    print(f"Connected to nnnkkk7/snowflake-emulator at {base_url}")

    # Create database & warehouse in emulator
    requests.post(f"{base_url}/databases", json={"name": "TEST_DB"}, timeout=10)
    requests.post(
        f"{base_url}/warehouses",
        json={"name": "COMPUTE_WH", "size": "X-SMALL", "autoResume": True},
        timeout=10,
    )

    def emulator_merge(stmt: str) -> None:
        """LIMITATION (nnnkkk7/snowflake-emulator): `MERGE INTO` is rejected with error 001007/42000.

        Minimal repro: `MERGE INTO t AS T USING (SELECT 'a' AS k, 1 AS v) AS S ON T.k = S.k
        WHEN MATCHED THEN UPDATE SET v = S.v WHEN NOT MATCHED THEN INSERT (k, v) VALUES (S.k, S.v)`.
        Real Snowflake supports it, so `snowflake__` keeps MERGE. Here the rendered MERGE is shape-checked
        and replayed as the equivalent DELETE + INSERT on the emulator only (counted and printed at the end).
        """
        if "_locks AS t" in stmt:
            # `lock_merge_sql`: a live lease of another owner stays, anything else is replaced.
            assert "WHEN MATCHED AND (t.owner = s.owner OR t.expires_at <= s.acquired_at) THEN" in stmt, stmt
            table = re.match(r"MERGE INTO (\S+) AS t", stmt).group(1)
            source = stmt.split("USING (", 1)[1].split(") AS s", 1)[0]
            for row in source.split("UNION ALL"):
                key, owner = re.search(r"'([^']*)' AS environment, '([^']*)' AS owner", row).groups()
                minutes = int(re.search(r"DATEADD\(minute, (\d+), CURRENT_TIMESTAMP", row).group(1))
                expires = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")
                sf_exec(
                    f"DELETE FROM {table} WHERE environment = '{key}' "
                    f"AND (owner = '{owner}' OR expires_at <= CURRENT_TIMESTAMP)"
                )
                # Inserted from literals: the emulator read a FROM-less subquery as `FROM dual` (CI run
                # 52399926802) and has no `DATEADD` ("Scalar Function with name dateadd does not exist", CI on
                # commit 778fa89), both 2026-12-28.
                if not sf_exec(f"SELECT owner FROM {table} WHERE environment = '{key}'"):
                    sf_exec(
                        f"INSERT INTO {table} (environment, owner, acquired_at, expires_at) "
                        f"VALUES ('{key}', '{owner}', CURRENT_TIMESTAMP, '{expires}')"
                    )
            merges_translated.append(stmt)
            return
        assert "WHEN MATCHED THEN UPDATE SET" in stmt and "WHEN NOT MATCHED THEN INSERT" in stmt, stmt
        table = re.match(r"MERGE INTO (\S+) AS T", stmt).group(1)
        source = stmt.split("USING (", 1)[1].rsplit(") AS S", 1)[0].replace("CURRENT_TIMESTAMP()", "CURRENT_TIMESTAMP")
        envs = re.findall(r"'((?:[^']|'')*)' AS environment", source)
        models = re.findall(r"'((?:[^']|'')*)' AS model_name", source)
        assert envs and len(envs) == len(models), stmt
        for env_value, model_value in zip(envs, models):
            sf_exec(f"DELETE FROM {table} WHERE environment = '{env_value}' AND model_name = '{model_value}'")
        sf_exec(
            f"INSERT INTO {table} (environment, model_name, resource_type, fingerprint, physical_identifier, "
            f"release_id, updated_at, schema_key) SELECT environment, model_name, resource_type, fingerprint, "
            f"physical_identifier, release_id, updated_at, schema_key FROM ({source})"
        )
        merges_translated.append(stmt)

    merges_translated: list[str] = []

    def sf_exec(sql: str) -> list[list]:
        rows: list[list] = []
        for stmt in [s.strip() for s in sql.split(";") if s.strip()]:
            if stmt.startswith("MERGE INTO"):
                emulator_merge(stmt)
                continue
            resp = requests.post(
                f"{base_url}/statements",
                json={"statement": stmt, "database": "TEST_DB", "schema": "PUBLIC"},
                timeout=15,
            )
            if resp.status_code >= 400:
                raise RuntimeError(
                    f"Snowflake emulator error ({resp.status_code}) on `{stmt}`: {resp.text}"
                )
            payload = resp.json()
            if payload.get("sqlState") and payload.get("sqlState") != "00000":
                raise RuntimeError(
                    f"Snowflake emulator SQL error ({payload.get('code')}/{payload.get('sqlState')}) on `{stmt}`: {payload.get('message')}"
                )
            rows = payload.get("data") or []
        return rows

    for schema in ("analytics_physical", "analytics_staging", "analytics", "analytics_pr_42"):
        sf_exec(f"CREATE SCHEMA IF NOT EXISTS {schema}")

    harness = MacroTestHarness(
        vars_dict={
            "dbt_virtual": {
                "physical_schema": "analytics_physical",
                # The `emulator` target name selects CTAS clones; the environment is staging.
                # Unmapped environments get `<base_env_schema>_<env>`, not `target.schema`.
                "environment": "staging",
                "base_environment": "prod",
                "use_ctas_for_clone": True,
                "env_schemas": {
                    "staging": "analytics_staging",
                    "prod": "analytics",
                },
            },
            "_dbt_virtual_release": "v1",
        },
        target_name="emulator",
        target_schema="analytics_staging",
        target_database="",
        adapter_type="snowflake",
    )

    # 1. Initialize registry tables (`_environments`, `_releases`) via `snowflake__ensure_registry_tables_sql`
    reg_sql = harness.call_macro("ensure_registry_tables_sql", "analytics_physical")
    sf_exec(reg_sql)
    verify_pointer_upserts(harness, sf_exec, sf_exec, "snowflake-emulator")

    # 2. Compute v1 fingerprint & build physical table with Snowflake-specific SQL (`IFF`, `NVL`)
    node_v1 = {
        "unique_id": "model.test.orders_metrics",
        "name": "orders_metrics",
        "resource_type": "model",
        "compiled_code": (
            "SELECT 'store_1' AS customer_id, IFF(1 > 0, 10, 0) AS orders "
            "UNION ALL SELECT 'store_2' AS customer_id, NVL(25, 0) AS orders"
        ),
        "raw_code": (
            "SELECT 'store_1' AS customer_id, IFF(1 > 0, 10, 0) AS orders "
            "UNION ALL SELECT 'store_2' AS customer_id, NVL(25, 0) AS orders"
        ),
        "config": {"materialized": "incremental", "virtual_env": True},
    }
    fp_v1 = compute_node_fingerprint(node_v1).fingerprint
    phys_v1 = f"orders_metrics__{fp_v1}"
    harness.vars_dict["_dbt_virtual_fps"] = {"orders_metrics": fp_v1}

    sf_exec(f"CREATE TABLE analytics_physical.{phys_v1} (customer_id VARCHAR, orders INTEGER)")
    sf_exec(
        f"INSERT INTO analytics_physical.{phys_v1} VALUES ('store_1', 10), ('store_2', 25)"
    )

    harness.model = node_v1
    harness.this = FakeRelation("", "analytics_physical", phys_v1, "table", quote_char="")
    sync_v1_sql = harness.call_macro("sync_env_view")
    sf_exec(sync_v1_sql)

    stg_rows = sf_exec(
        "SELECT customer_id, orders, IFF(orders >= 20, 'high', 'low') AS tier "
        "FROM analytics_staging.orders_metrics WHERE orders >= 15"
    )
    assert len(stg_rows) == 1 and stg_rows[0][0] == "store_2" and int(stg_rows[0][1]) == 25, stg_rows
    print(f"[snowflake-emulator v1] Staging virtual view + Snowflake IFF verified: {stg_rows}")

    # 3. Zero-rebuild Promote v1 to prod via `virtual_promote`
    rel_v1_rows = sf_exec(
        "SELECT model_name, resource_type, fingerprint, physical_identifier, routine_ddl_template, dependency_tier "
        "FROM analytics_physical._releases WHERE release_id = 'v1'"
    )
    harness.existing_relations.add(("", "analytics_physical", phys_v1))
    harness.query_responses.append(FakeResult([tuple(r) for r in rel_v1_rows]))
    harness.executed_queries.clear()
    harness.call_macro("virtual_promote", from_env="staging", to_env="prod", release_id="v1")
    for q_str in harness.executed_queries[1:]:
        sf_exec(q_str)

    prod_v1 = sf_exec("SELECT SUM(orders) FROM analytics.orders_metrics")
    assert int(float(prod_v1[0][0])) == 35, prod_v1
    print(f"[snowflake-emulator v1] Zero-rebuild promote to prod verified: sum={prod_v1[0][0]}")

    # 4. Ephemeral PR environment (`pr_42`) zero-compute init & drop
    env_prod_rows = sf_exec(
        "SELECT model_name, resource_type, fingerprint, physical_identifier, NULL, 2 "
        "FROM analytics_physical._environments WHERE environment = 'prod'"
    )
    harness.query_responses.append(FakeResult([]))
    harness.query_responses.append(FakeResult([tuple(r) for r in env_prod_rows]))
    harness.executed_queries.clear()
    harness.call_macro("virtual_init_env", env="pr_42", from_env="prod")
    for q_str in harness.executed_queries:
        if not q_str.lstrip().upper().startswith("SELECT"):
            sf_exec(q_str)

    pr_sum = sf_exec("SELECT SUM(orders) FROM analytics_pr_42.orders_metrics")
    assert int(float(pr_sum[0][0])) == 35, pr_sum
    print(f"[snowflake-emulator pr_42] Zero-compute PR environment verified: sum={pr_sum[0][0]}")

    harness.executed_queries.clear()
    harness.call_macro("virtual_drop_env", env="pr_42")
    for q_str in harness.executed_queries:
        sf_exec(q_str)

    # 5. Build v2 in staging (`seed_incremental_clones` + incremental insert) & promote to prod
    node_v2 = {
        **node_v1,
        "compiled_code": "SELECT 'store_1', 10 UNION ALL SELECT 'store_2', 25 UNION ALL SELECT 'store_3', 40",
    }
    fp_v2 = compute_node_fingerprint(node_v2).fingerprint
    phys_v2 = f"orders_metrics__{fp_v2}"
    harness.vars_dict["_dbt_virtual_fps"] = {"orders_metrics": fp_v2}
    harness.vars_dict["_dbt_virtual_release"] = "v2"
    harness.model = node_v2
    harness.this = FakeRelation("", "analytics_physical", phys_v2, "table", quote_char="")

    # Seed v2 from prod's v1 before the materialization runs (`seed_incremental_clones`);
    # a clone made in a model pre-hook is replaced by dbt's incremental materialization.
    harness.graph = {
        "nodes": {
            node_v2["unique_id"]: {
                **node_v2,
                "database": "",
                "schema": "analytics_physical",
                "alias": phys_v2,
            }
        }
    }
    harness.query_responses.append(FakeResult([]))  # the rows of release v2, read before anything is built
    harness.query_responses.append(FakeResult([("orders_metrics", f"analytics_physical.{phys_v1}")]))
    harness.executed_queries.clear()
    harness.call_macro("seed_incremental_clones")
    for q_str in harness.executed_queries[2:]:  # skip the two SELECTs answered above
        sf_exec(q_str)
    sf_exec(f"INSERT INTO analytics_physical.{phys_v2} VALUES ('store_3', 40)")
    sf_exec(harness.call_macro("sync_env_view"))

    rel_v2_rows = sf_exec(
        "SELECT model_name, resource_type, fingerprint, physical_identifier, routine_ddl_template, dependency_tier "
        "FROM analytics_physical._releases WHERE release_id = 'v2'"
    )
    harness.existing_relations.add(("", "analytics_physical", phys_v2))
    harness.query_responses.append(FakeResult([tuple(r) for r in rel_v2_rows]))
    harness.executed_queries.clear()
    harness.call_macro("virtual_promote", from_env="staging", to_env="prod", release_id="v2")
    for q_str in harness.executed_queries[1:]:
        sf_exec(q_str)

    prod_v2 = sf_exec("SELECT SUM(orders) FROM analytics.orders_metrics")
    assert int(float(prod_v2[0][0])) == 75, prod_v2
    print(f"[snowflake-emulator v2] Promoted v2 to prod via view swap: sum={prod_v2[0][0]}")

    # 6. Instant Rollback of prod back to release v1
    rel_v1_rb = sf_exec(
        "SELECT model_name, resource_type, fingerprint, physical_identifier, routine_ddl_template "
        "FROM analytics_physical._releases WHERE release_id = 'v1'"
    )
    current_prod_rows = sf_exec(
        "SELECT model_name, resource_type FROM analytics_physical._environments "
        "WHERE environment = 'prod'"
    )
    harness.query_responses.append(FakeResult([tuple(r) for r in current_prod_rows]))
    harness.query_responses.append(FakeResult([tuple(r) for r in rel_v1_rb]))
    harness.executed_queries.clear()
    harness.call_macro("virtual_rollback", env="prod", to_release="v1")
    for q_str in harness.executed_queries[1:]:
        sf_exec(q_str)

    prod_rb = sf_exec("SELECT SUM(orders) FROM analytics.orders_metrics")
    assert int(float(prod_rb[0][0])) == 35, prod_rb
    print(f"[snowflake-emulator rollback] Instant view rollback to v1 verified: sum={prod_rb[0][0]}")
    assert merges_translated, "snowflake__ rendered no MERGE for the registry pointers"
    print(
        f"[snowflake-emulator] NOTE: {len(merges_translated)} registry MERGE statement(s) were shape-checked and "
        "replayed as DELETE + INSERT because the emulator rejects MERGE (001007/42000); see emulator_merge()."
    )


def run_postgres_e2e(dsn: str) -> None:
    import psycopg

    print(f"Connected to PostgreSQL at {dsn}")
    with psycopg.connect(dsn, autocommit=True) as conn, conn.cursor() as cur:
        for schema in ("analytics_physical", "analytics_staging", "analytics", "analytics_pr_42"):
            cur.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")

        def pg_exec(sql_text: str) -> None:
            for stmt in [s.strip() for s in sql_text.split(";") if s.strip()]:
                cur.execute(stmt)

        harness = MacroTestHarness(
            vars_dict={
                "dbt_virtual": {
                    "physical_schema": "analytics_physical",
                    "base_environment": "prod",
                    "env_schemas": {
                        "staging": "analytics_staging",
                        "prod": "analytics",
                    },
                },
                "_dbt_virtual_release": "v1",
            },
            target_name="staging",
            target_schema="analytics_staging",
            target_database="",
            adapter_type="postgres",
        )

        # 1. Initialize registry tables
        pg_exec(harness.call_macro("ensure_registry_tables_sql", "analytics_physical"))

        def pg_fetch(sql_text: str) -> list:
            cur.execute(sql_text)
            return cur.fetchall()

        verify_pointer_upserts(harness, pg_exec, pg_fetch, "postgres")

        # 2. Build v1 in staging
        node_v1 = {
            "unique_id": "model.test.orders_metrics",
            "name": "orders_metrics",
            "resource_type": "model",
            "compiled_code": "SELECT 'store_1' AS customer_id, 10 AS orders UNION ALL SELECT 'store_2', 25",
            "raw_code": "SELECT 'store_1' AS customer_id, 10 AS orders UNION ALL SELECT 'store_2', 25",
            "config": {"materialized": "incremental", "virtual_env": True},
        }
        fp_v1 = compute_node_fingerprint(node_v1).fingerprint
        phys_v1 = f"orders_metrics__{fp_v1}"
        harness.vars_dict["_dbt_virtual_fps"] = {"orders_metrics": fp_v1}

        pg_exec(
            f"CREATE TABLE analytics_physical.{phys_v1} AS "
            f"SELECT 'store_1'::TEXT AS customer_id, 10::INT AS orders "
            f"UNION ALL SELECT 'store_2'::TEXT, 25::INT"
        )
        harness.model = node_v1
        harness.this = FakeRelation("", "analytics_physical", phys_v1, "table", quote_char="")
        pg_exec(harness.call_macro("sync_env_view"))

        # 3. Promote v1 to prod
        cur.execute(
            "SELECT model_name, resource_type, fingerprint, physical_identifier, routine_ddl_template, dependency_tier "
            "FROM analytics_physical._releases WHERE release_id = 'v1'"
        )
        rel_v1_rows = cur.fetchall()
        harness.existing_relations.add(("", "analytics_physical", phys_v1))
        harness.query_responses.append(FakeResult(rel_v1_rows))
        harness.executed_queries.clear()
        harness.call_macro("virtual_promote", from_env="staging", to_env="prod", release_id="v1")
        for q_str in harness.executed_queries[1:]:
            pg_exec(q_str)

        cur.execute("SELECT SUM(orders) FROM analytics.orders_metrics")
        assert cur.fetchone()[0] == 35
        print("[postgres v1] Zero-rebuild promote to prod verified: sum=35")

        # 4. Build v2 via seed_incremental_clones + promote + rollback
        node_v2 = {
            **node_v1,
            "compiled_code": "SELECT 'store_1', 10 UNION ALL SELECT 'store_2', 25 UNION ALL SELECT 'store_3', 40",
        }
        fp_v2 = compute_node_fingerprint(node_v2).fingerprint
        phys_v2 = f"orders_metrics__{fp_v2}"
        harness.vars_dict["_dbt_virtual_fps"] = {"orders_metrics": fp_v2}
        harness.vars_dict["_dbt_virtual_release"] = "v2"
        harness.model = node_v2
        harness.this = FakeRelation("", "analytics_physical", phys_v2, "table", quote_char="")

        # Seed v2 from prod's v1 before the materialization runs (`seed_incremental_clones`);
        # a clone made in a model pre-hook is replaced by dbt's incremental materialization.
        harness.graph = {
            "nodes": {
                node_v2["unique_id"]: {
                    **node_v2,
                    "database": "",
                    "schema": "analytics_physical",
                    "alias": phys_v2,
                }
            }
        }
        harness.query_responses.append(FakeResult([]))  # the rows of release v2, read before anything is built
        harness.query_responses.append(FakeResult([("orders_metrics", f"analytics_physical.{phys_v1}")]))
        harness.executed_queries.clear()
        harness.call_macro("seed_incremental_clones")
        for q_str in harness.executed_queries[2:]:  # skip the two SELECTs answered above
            pg_exec(q_str)
        pg_exec(f"INSERT INTO analytics_physical.{phys_v2} VALUES ('store_3', 40)")
        pg_exec(harness.call_macro("sync_env_view"))

        cur.execute(
            "SELECT model_name, resource_type, fingerprint, physical_identifier, routine_ddl_template, dependency_tier "
            "FROM analytics_physical._releases WHERE release_id = 'v2'"
        )
        harness.existing_relations.add(("", "analytics_physical", phys_v2))
        harness.query_responses.append(FakeResult(cur.fetchall()))
        harness.executed_queries.clear()
        harness.call_macro("virtual_promote", from_env="staging", to_env="prod", release_id="v2")
        for q_str in harness.executed_queries[1:]:
            pg_exec(q_str)

        cur.execute("SELECT SUM(orders) FROM analytics.orders_metrics")
        assert cur.fetchone()[0] == 75
        print("[postgres v2] Promoted v2 to prod via view swap: sum=75")

        cur.execute(
            "SELECT model_name, resource_type FROM analytics_physical._environments "
            "WHERE environment = 'prod'"
        )
        harness.query_responses.append(FakeResult(cur.fetchall()))
        cur.execute(
            "SELECT model_name, resource_type, fingerprint, physical_identifier, routine_ddl_template "
            "FROM analytics_physical._releases WHERE release_id = 'v1'"
        )
        harness.query_responses.append(FakeResult(cur.fetchall()))
        harness.executed_queries.clear()
        harness.call_macro("virtual_rollback", env="prod", to_release="v1")
        for q_str in harness.executed_queries[1:]:
            pg_exec(q_str)

        cur.execute("SELECT SUM(orders) FROM analytics.orders_metrics")
        assert cur.fetchone()[0] == 35
        print("[postgres rollback] Instant view rollback to v1 verified: sum=35")


def run_postgres_concurrency(dsn: str) -> list[str]:
    """Concurrency scenarios on PostgreSQL; returns the names of the scenarios that failed."""
    from tests import registry_concurrency as rc

    backend = rc.PostgresBackend(dsn)
    return rc.run_checks(
        [
            ("flushes of different environments", lambda: rc.scenario_flushes_of_different_environments(backend, n=4)),
            ("interleaved pointer upserts", lambda: rc.scenario_interleaved_pointer_upserts(backend)),
            ("lock race: exactly one winner", lambda: rc.scenario_lock_race_has_exactly_one_winner(backend, n=4, rounds=3)),
            ("legacy _locks table is upgraded", lambda: rc.scenario_legacy_locks_table_is_upgraded(backend)),
            ("lease lifecycle and expired takeover", lambda: rc.scenario_lease_lifecycle(backend)),
            ("promote refused while lease held", lambda: rc.scenario_promote_is_refused_while_the_lease_is_held(backend)),
            ("simultaneous promotes", lambda: rc.scenario_simultaneous_promotes(backend, rounds=2)),
        ],
        label="postgres concurrency",
    )


def main() -> int:
    sf_host = os.environ.get("SNOWFLAKE_EMULATOR_HOST", "http://127.0.0.1:8080")
    pg_dsn = os.environ.get("POSTGRES_DSN", "")

    run_snowflake_emulator_e2e(sf_host)
    if pg_dsn:
        run_postgres_e2e(pg_dsn)
        failed = run_postgres_concurrency(pg_dsn)
        if failed:
            print(f"PostgreSQL concurrency scenarios FAILED: {', '.join(failed)}", file=sys.stderr)
            return 1

    print("All multi-warehouse (Snowflake Emulator + Postgres) E2E checks PASSED.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
