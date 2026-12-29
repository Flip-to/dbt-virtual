from __future__ import annotations

from pathlib import Path

import pytest

from dbt_virtual.fingerprint import (
    canonicalize_sql_ast,
    compute_manifest_fingerprints,
    compute_node_fingerprint,
    extract_relevant_config,
    extract_sql_output_columns,
    is_virtual_node,
    normalize_sql,
    write_fingerprints_file,
)


def _make_node(
    name: str = "orders_metrics",
    *,
    compiled_code: str = "SELECT customer_id, COUNT(*) AS c FROM `proj.analytics_staging.events` GROUP BY 1",
    raw_code: str = "SELECT customer_id, COUNT(*) AS c FROM {{ ref('events') }} GROUP BY 1",
    schema: str = "analytics_staging",
    materialized: str = "incremental",
    virtual_env: bool = True,
    depends_on: list[str] | None = None,
    epoch: int = 1,
) -> dict:
    return {
        "unique_id": f"model.test.{name}",
        "name": name,
        "alias": name,
        "resource_type": "model",
        "schema": schema,
        "compiled_code": compiled_code,
        "raw_code": raw_code,
        "config": {
            "materialized": materialized,
            "incremental_strategy": "insert_overwrite",
            "partition_by": {"field": "order_date", "data_type": "date"},
            "cluster_by": ["customer_id"],
            "virtual_env": virtual_env,
            "virtual_env_epoch": epoch,
        },
        "depends_on": {"nodes": depends_on or []},
    }


def test_is_virtual_node() -> None:
    assert is_virtual_node(_make_node(virtual_env=True)) is True
    assert is_virtual_node(_make_node(virtual_env=False)) is False
    assert is_virtual_node({"resource_type": "test", "config": {"virtual_env": True}}) is False


def test_duplicate_virtual_model_names_fail_before_fingerprinting() -> None:
    first = _make_node(name="shared_model")
    second = {**_make_node(name="shared_model"), "unique_id": "model.other.shared_model"}

    try:
        compute_manifest_fingerprints(
            {"nodes": {first["unique_id"]: first, second["unique_id"]: second}}
        )
        raise AssertionError("Expected duplicate virtual model names to be rejected")
    except ValueError as exc:
        assert "Duplicate virtual model name 'shared_model'" in str(exc)


def test_target_schema_invariance() -> None:
    """Compiling the same model under staging vs prod must yield the exact same fingerprint."""
    node_staging = _make_node(
        compiled_code=(
            "/* dbt comment */\n"
            "SELECT * FROM `my_proj`.`analytics_staging`.events "
            "WHERE dt > (SELECT MAX(dt) FROM `my_proj`.`analytics_physical`.orders_metrics__abcdef123456)"
        ),
        schema="analytics_staging",
    )
    node_prod = _make_node(
        compiled_code=(
            "SELECT * FROM `my_proj`.`analytics`.events\n"
            "WHERE dt > (SELECT MAX(dt) FROM `my_proj`.`analytics_physical`.orders_metrics__999999999999)"
        ),
        schema="analytics",
    )
    known = ["analytics_staging", "analytics", "analytics_physical"]
    fp_stg = compute_node_fingerprint(node_staging, known_schemas=known)
    fp_prod = compute_node_fingerprint(node_prod, known_schemas=known)

    assert fp_stg.fingerprint == fp_prod.fingerprint
    assert fp_stg.physical_identifier == f"orders_metrics__{fp_stg.fingerprint}"


def test_sql_or_config_change_invalidates_fingerprint() -> None:
    base = compute_node_fingerprint(_make_node())
    changed_sql = compute_node_fingerprint(
        _make_node(compiled_code="SELECT customer_id, SUM(x) FROM `proj.analytics_staging.events` GROUP BY 1")
    )
    changed_epoch = compute_node_fingerprint(_make_node(epoch=2))

    assert base.fingerprint != changed_sql.fingerprint
    assert base.fingerprint != changed_epoch.fingerprint


def test_virtual_table_alias_override_fails_clearly() -> None:
    node = _make_node()
    node["alias"] = "legacy_orders"

    try:
        compute_node_fingerprint(node)
        raise AssertionError("Expected virtual alias override to be rejected")
    except ValueError as exc:
        assert "currently requires alias to match the model name" in str(exc)

    generated_alias_node = _make_node()
    generated_alias_node["alias"] = "orders_metrics__abcdef123456"
    assert compute_node_fingerprint(generated_alias_node).physical_identifier.startswith(
        "orders_metrics__"
    )

    pinned_alias_node = _make_node()
    pinned_alias_node["config"]["physical_version"] = "pinned_fp_v1"
    pinned_alias_node["alias"] = "orders_metrics__pinned_fp_v1"
    assert compute_node_fingerprint(pinned_alias_node).physical_identifier == (
        "orders_metrics__pinned_fp_v1"
    )


def test_merkle_dag_upstream_propagation(tmp_path: Path) -> None:
    """Changing an upstream virtualized model must propagate a new fingerprint to downstream nodes."""
    parent_v1 = _make_node(
        name="orders_metrics",
        compiled_code="SELECT 1 AS a",
        raw_code="SELECT 1 AS a",
    )
    child_tvf = _make_node(
        name="tvf_orders_report",
        materialized="table_function",
        compiled_code="SELECT a FROM `proj.analytics_staging.orders_metrics`",
        raw_code="SELECT a FROM {{ ref('orders_metrics') }}",
        depends_on=["model.test.orders_metrics"],
    )

    manifest_v1 = {
        "nodes": {
            parent_v1["unique_id"]: parent_v1,
            child_tvf["unique_id"]: child_tvf,
        }
    }
    fps_v1 = compute_manifest_fingerprints(manifest_v1, known_schemas=["analytics_staging"])

    parent_v2 = _make_node(
        name="orders_metrics",
        compiled_code="SELECT 2 AS a",
        raw_code="SELECT 2 AS a",
    )
    manifest_v2 = {
        "nodes": {
            parent_v2["unique_id"]: parent_v2,
            child_tvf["unique_id"]: child_tvf,
        }
    }
    fps_v2 = compute_manifest_fingerprints(manifest_v2, known_schemas=["analytics_staging"])

    assert fps_v1["model.test.orders_metrics"].fingerprint != fps_v2["model.test.orders_metrics"].fingerprint
    assert fps_v1["model.test.tvf_orders_report"].fingerprint != fps_v2["model.test.tvf_orders_report"].fingerprint
    # TVF physical identifier stays logical name (deployed per env schema)
    assert fps_v1["model.test.tvf_orders_report"].physical_identifier == "tvf_orders_report"

    out_path = tmp_path / ".dbt_virtual" / "fingerprints.json"
    write_fingerprints_file(fps_v2, out_path)
    assert out_path.exists()


def test_nonvirtual_model_dependency_change_invalidates_virtual_fingerprint() -> None:
    upstream_v1 = _make_node(
        name="shared_orders",
        compiled_code="SELECT 1 AS a",
        raw_code="SELECT 1 AS a",
        virtual_env=False,
        materialized="table",
    )
    downstream = _make_node(
        name="virtual_report",
        compiled_code="SELECT a FROM `proj.analytics_staging.shared_orders`",
        raw_code="SELECT a FROM {{ ref('shared_orders') }}",
        depends_on=[upstream_v1["unique_id"]],
    )
    manifest_v1 = {"nodes": {upstream_v1["unique_id"]: upstream_v1, downstream["unique_id"]: downstream}}

    upstream_v2 = _make_node(
        name="shared_orders",
        compiled_code="SELECT 2 AS a",
        raw_code="SELECT 2 AS a",
        virtual_env=False,
        materialized="table",
    )
    manifest_v2 = {"nodes": {upstream_v2["unique_id"]: upstream_v2, downstream["unique_id"]: downstream}}

    fp_v1 = compute_manifest_fingerprints(manifest_v1)[downstream["unique_id"]]
    fp_v2 = compute_manifest_fingerprints(manifest_v2)[downstream["unique_id"]]

    assert fp_v1.fingerprint != fp_v2.fingerprint


def test_nonvirtual_dependencies_remain_target_invariant_with_known_schemas() -> None:
    upstream_staging = _make_node(
        name="shared_orders",
        schema="analytics_staging",
        compiled_code="SELECT id FROM `proj.analytics_staging.raw_events`",
        raw_code="SELECT id FROM {{ ref('raw_events') }}",
        virtual_env=False,
        materialized="table",
    )
    child_staging = _make_node(
        name="virtual_report",
        schema="analytics_staging",
        compiled_code="SELECT id FROM `proj.analytics_staging.shared_orders`",
        raw_code="SELECT id FROM {{ ref('shared_orders') }}",
        depends_on=[upstream_staging["unique_id"]],
    )
    staging_manifest = {
        "nodes": {
            upstream_staging["unique_id"]: upstream_staging,
            child_staging["unique_id"]: child_staging,
        }
    }

    upstream_prod = _make_node(
        name="shared_orders",
        schema="analytics",
        compiled_code="SELECT id FROM `proj.analytics.raw_events`",
        raw_code="SELECT id FROM {{ ref('raw_events') }}",
        virtual_env=False,
        materialized="table",
    )
    child_prod = _make_node(
        name="virtual_report",
        schema="analytics",
        compiled_code="SELECT id FROM `proj.analytics.shared_orders`",
        raw_code="SELECT id FROM {{ ref('shared_orders') }}",
        depends_on=[upstream_prod["unique_id"]],
    )
    prod_manifest = {
        "nodes": {
            upstream_prod["unique_id"]: upstream_prod,
            child_prod["unique_id"]: child_prod,
        }
    }
    known_schemas = ["analytics_staging", "analytics"]

    staging_fp = compute_manifest_fingerprints(
        staging_manifest, known_schemas=known_schemas
    )[child_staging["unique_id"]]
    prod_fp = compute_manifest_fingerprints(prod_manifest, known_schemas=known_schemas)[
        child_prod["unique_id"]
    ]

    assert staging_fp.fingerprint == prod_fp.fingerprint


def test_normalize_sql_strips_comments_and_fp_suffixes() -> None:
    raw = "/* query_tag: abc */ SELECT * FROM `p.analytics_physical.my_table__0123456789ab` WHERE x = 1"
    cleaned = normalize_sql(
        raw,
        self_identifier="my_table__0123456789ab",
        known_schemas=["analytics_physical"],
    )
    assert "0123456789ab" not in cleaned
    assert "__DBT_VIRTUAL_THIS__" in cleaned
    # The node's own three-part name collapses to one token (its project and dataset differ per target).
    assert "FROM __DBT_VIRTUAL_THIS__ WHERE" in cleaned


def test_sqlglot_ast_canonicalization_and_column_extraction() -> None:
    """Cosmetic SQL differences (case, line comments, whitespace) must produce identical AST SQL."""
    sql_a = """
    -- leading line comment
    select
        customer_id,
        cast(sum(orders) as int64) as total_orders
    from `proj.analytics.events`
    group by 1
    """
    sql_b = "SELECT customer_id, CAST(SUM(orders) AS INT64) AS total_orders FROM `proj.analytics.events` GROUP BY 1"

    assert normalize_sql(sql_a) == normalize_sql(sql_b)
    assert canonicalize_sql_ast(sql_a) == canonicalize_sql_ast(sql_b)

    cols = extract_sql_output_columns(sql_b)
    assert cols == {"customer_id": "", "total_orders": "INT64"}

    # Wildcard projections make the complete output schema unknown; don't return a partial set.
    assert extract_sql_output_columns("SELECT *, id FROM source_table") == {}
    assert extract_sql_output_columns("SELECT source_table.* FROM source_table") == {}


def test_normalize_sql_preserves_comment_markers_inside_quoted_values() -> None:
    line_comment_marker = "SELECT 'value--still data' AS result"
    block_comment_marker = "SELECT 'value/*still data*/' AS result"

    assert normalize_sql(line_comment_marker) == line_comment_marker
    assert normalize_sql(block_comment_marker) == block_comment_marker


def test_fingerprint_changes_when_quoted_value_contains_comment_marker() -> None:
    base_node = {
        "unique_id": "model.test.comment_marker",
        "name": "comment_marker",
        "resource_type": "model",
        "config": {"materialized": "table"},
    }
    line_comment_sql = "SELECT 'value--different' AS result"
    block_comment_sql = "SELECT 'value/*different*/' AS result"
    plain_sql = "SELECT 'value' AS result"

    line_comment_fp = compute_node_fingerprint(
        {**base_node, "compiled_code": line_comment_sql, "raw_code": line_comment_sql}
    )
    block_comment_fp = compute_node_fingerprint(
        {**base_node, "compiled_code": block_comment_sql, "raw_code": block_comment_sql}
    )
    plain_fp = compute_node_fingerprint(
        {**base_node, "compiled_code": plain_sql, "raw_code": plain_sql}
    )

    assert line_comment_fp.fingerprint != plain_fp.fingerprint
    assert block_comment_fp.fingerprint != plain_fp.fingerprint


def test_fingerprint_suffix_normalization_preserves_string_literals_in_same_scan() -> None:
    first_sql = "SELECT 'customer__deadbeef123456' AS label"
    second_sql = "SELECT 'customer__cafebabe123456' AS label"
    assert normalize_sql(first_sql) != normalize_sql(second_sql)
    assert normalize_sql(
        "SELECT * FROM `proj.analytics.orders__deadbeef123456`"
    ) == normalize_sql("SELECT * FROM `proj.analytics.orders`")

    base = _make_node(compiled_code=first_sql, raw_code=first_sql)
    changed = _make_node(compiled_code=second_sql, raw_code=second_sql)
    assert compute_node_fingerprint(base).fingerprint != compute_node_fingerprint(changed).fingerprint


def test_bigquery_double_quoted_strings_keep_fingerprint_shaped_text() -> None:
    first_sql = 'SELECT "customer__deadbeef123456" AS label'
    second_sql = 'SELECT "customer__cafebabe123456" AS label'
    assert normalize_sql(first_sql, use_ast=False) != normalize_sql(second_sql, use_ast=False)
    # Postgres double quotes are identifiers, so the physical suffix is still normalized.
    assert normalize_sql(
        'SELECT * FROM "analytics"."orders__deadbeef123456"', use_ast=False, dialect="postgres"
    ) == normalize_sql('SELECT * FROM "analytics"."orders"', use_ast=False, dialect="postgres")


def test_postgres_comment_scanner_does_not_treat_backslash_as_string_escape() -> None:
    sql = "SELECT 'a\\' -- trailing comment'"

    assert normalize_sql(sql, use_ast=False, dialect="postgres") == "SELECT 'a\\'"

    node = _make_node(compiled_code=sql, raw_code=sql)
    without_comment = _make_node(compiled_code="SELECT 'a\\'", raw_code="SELECT 'a\\'")
    with_comment = compute_manifest_fingerprints(
        {
            "metadata": {"adapter_type": "postgres"},
            "nodes": {node["unique_id"]: node},
        }
    )[node["unique_id"]]
    clean = compute_manifest_fingerprints(
        {
            "metadata": {"adapter_type": "postgres"},
            "nodes": {without_comment["unique_id"]: without_comment},
        }
    )[without_comment["unique_id"]]
    assert with_comment.fingerprint == clean.fingerprint


def test_physical_version_pinning_and_forward_only_config() -> None:
    """Verify SQLMesh-style physical_version pinning and forward_only config extraction."""
    node_default = _make_node(
        compiled_code="SELECT 1 AS id",
    )
    node_pinned = _make_node(
        compiled_code="SELECT 2 AS id_changed",
    )
    node_pinned["config"]["physical_version"] = "pinned_fp_v1"
    node_pinned["config"]["forward_only"] = True
    fp_default = compute_node_fingerprint(node_default)
    fp_pinned = compute_node_fingerprint(node_pinned)
    assert fp_default.fingerprint != "pinned_fp_v1"
    assert fp_pinned.fingerprint == "pinned_fp_v1"
    assert fp_pinned.physical_identifier == "orders_metrics__pinned_fp_v1"
    cfg_payload = extract_relevant_config(node_pinned)
    assert cfg_payload.get("forward_only") is True
    assert cfg_payload.get("physical_version") == "pinned_fp_v1"


def test_property_based_sql_normalization_and_dag_determinism() -> None:
    """Property-based fuzzing for SQL normalization idempotence and Merkle-DAG determinism."""
    from hypothesis import HealthCheck, given, settings
    from hypothesis import strategies as st

    ident_strategy = st.from_regex(r"[a-z][a-z0-9_]{1,12}", fullmatch=True)
    ws_strategy = st.sampled_from([" ", "  ", "\n", "\t", " /* comment */ "])

    # Each example parses SQL with sqlglot; generation is slow on some CI hosts (seen 2026-11-04 on
    # Windows: FailedHealthCheck too_slow), which says nothing about the invariants under test.
    @settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(
        col1=ident_strategy,
        col2=ident_strategy,
        ws1=ws_strategy,
        ws2=ws_strategy,
        fp_hex=st.from_regex(r"[0-9a-f]{12}", fullmatch=True),
    )
    def _check_invariants(col1: str, col2: str, ws1: str, ws2: str, fp_hex: str) -> None:
        sql_raw = (
            f"SELECT{ws1}{col1},{ws2}COUNT(*) AS {col2} "
            f"FROM `proj.analytics_staging.tbl__{fp_hex}` GROUP BY 1"
        )
        norm1 = normalize_sql(
            sql_raw,
            self_identifier=f"tbl__{fp_hex}",
            known_schemas=["analytics_staging", "analytics"],
        )
        # Idempotence: normalizing an already-normalized query produces the exact same string
        norm2 = normalize_sql(
            norm1,
            self_identifier=f"tbl__{fp_hex}",
            known_schemas=["analytics_staging", "analytics"],
        )
        assert norm1 == norm2
        assert fp_hex not in norm1

        # Target-schema invariance: compiling against `analytics` vs `analytics_staging` yields identical fingerprint
        sql_prod = (
            f"SELECT {col1}, COUNT(*) AS {col2} "
            f"FROM `proj.analytics.tbl__abcdef012345` GROUP BY 1"
        )
        node_stg = _make_node(compiled_code=sql_raw, schema="analytics_staging")
        node_prd = _make_node(compiled_code=sql_prod, schema="analytics")
        fp_s = compute_node_fingerprint(
            node_stg, known_schemas=["analytics_staging", "analytics"]
        )
        fp_p = compute_node_fingerprint(
            node_prd, known_schemas=["analytics_staging", "analytics"]
        )
        assert fp_s.fingerprint == fp_p.fingerprint

    _check_invariants()




def test_run_hook_operation_nodes_are_not_virtual() -> None:
    """on-run-start hooks inherit `+virtual_env` from `models:` config; they are not deployable."""
    hook = {
        "unique_id": "operation.proj.proj-on-run-start-0",
        "name": "proj-on-run-start-0",
        "resource_type": "operation",
        "config": {"virtual_env": True, "materialized": "view"},
    }
    assert is_virtual_node(hook) is False
    manifest = {"nodes": {hook["unique_id"]: hook, "model.test.orders_metrics": _make_node()}}
    assert list(compute_manifest_fingerprints(manifest)) == ["model.test.orders_metrics"]


def test_unset_optional_configs_keep_existing_fingerprints() -> None:
    base = _make_node()
    noisy = _make_node()
    noisy["config"].update(
        {
            "require_partition_filter": None,
            "incremental_predicates": [],
            "sql_header": None,
            "contract": {"enforced": False},
            "pre-hook": [],
            "post-hook": [{"sql": "{{ dbt_virtual.sync_env_view() }}", "transaction": True}],
        }
    )
    assert compute_node_fingerprint(noisy).fingerprint == compute_node_fingerprint(base).fingerprint


def test_bigquery_table_options_hooks_and_contracts_change_fingerprint() -> None:
    """Settings that change table contents or options must produce a new physical table."""
    base_fp = compute_node_fingerprint(_make_node()).fingerprint
    changes = {
        "require_partition_filter": True,
        "partition_expiration_days": 30,
        "incremental_predicates": ["DBT_INTERNAL_DEST.order_date > '2026-01-01'"],
        "merge_update_columns": ["c"],
        "sql_header": "CREATE TEMP FUNCTION f(x INT64) AS (x + 1);",
        "pre-hook": [{"sql": "DELETE FROM {{ this }} WHERE c = 0", "transaction": True}],
    }
    for key, value in changes.items():
        node = _make_node()
        node["config"][key] = value
        assert compute_node_fingerprint(node).fingerprint != base_fp, key

    contract_v1 = _make_node()
    contract_v1["config"]["contract"] = {"enforced": True}
    contract_v1["columns"] = {"c": {"name": "c", "data_type": "INT64"}}
    contract_v2 = _make_node()
    contract_v2["config"]["contract"] = {"enforced": True}
    contract_v2["columns"] = {"c": {"name": "c", "data_type": "NUMERIC"}}
    assert (
        compute_node_fingerprint(contract_v1).fingerprint
        != compute_node_fingerprint(contract_v2).fingerprint
    )


def _env_manifest(parent_schema: str, env_schema: str, parent_sql: str = "select 1 as id") -> dict:
    """A virtual child that reads a non-virtual model, a virtual model and a seed."""
    return {
        "nodes": {
            "model.p.orders": {
                "unique_id": "model.p.orders", "name": "orders", "alias": "orders",
                "resource_type": "model", "schema": parent_schema,
                "compiled_code": parent_sql, "raw_code": parent_sql,
                "config": {"materialized": "table"}, "depends_on": {"nodes": []},
            },
            "seed.p.rates": {
                "unique_id": "seed.p.rates", "name": "rates", "alias": "rates",
                "resource_type": "seed", "schema": parent_schema,
                "checksum": {"name": "sha256", "checksum": "aaa111"},
                "config": {"materialized": "seed"}, "depends_on": {"nodes": []},
            },
            "model.p.up": {
                "unique_id": "model.p.up", "name": "up", "alias": "up__0123456789ab",
                "resource_type": "model", "schema": "analytics_physical",
                "compiled_code": "select 2 as id", "raw_code": "select 2 as id",
                "config": {"materialized": "table", "virtual_env": True},
                "depends_on": {"nodes": []},
            },
            "model.p.child": {
                "unique_id": "model.p.child", "name": "child", "alias": "child__0123456789ab",
                "resource_type": "model", "schema": "analytics_physical",
                "compiled_code": (
                    f"select o.id from `proj`.`{parent_schema}`.`orders` as o "
                    f"join `proj`.`{env_schema}`.`up` as u using (id) "
                    f"join `proj`.`{parent_schema}`.`rates` as r using (id)"
                ),
                "raw_code": (
                    "select o.id from {{ ref('orders') }} as o join {{ ref('up') }} as u using (id) "
                    "join {{ ref('rates') }} as r using (id)"
                ),
                "config": {"materialized": "table", "virtual_env": True},
                "depends_on": {"nodes": ["model.p.orders", "model.p.up", "seed.p.rates"]},
            },
        }
    }


def test_ref_locations_do_not_change_fingerprints_across_environments() -> None:
    """Dev/PR targets put models in other datasets than prod; that alone must not rebuild tables."""
    dev = compute_manifest_fingerprints(_env_manifest("rt_dev_someone", "rt_dev_someone"))
    prod = compute_manifest_fingerprints(_env_manifest("prod_derived", "prod"))
    assert dev["model.p.child"].fingerprint == prod["model.p.child"].fingerprint
    assert dev["model.p.up"].fingerprint == prod["model.p.up"].fingerprint


def test_parent_and_seed_changes_still_change_child_fingerprint() -> None:
    base = compute_manifest_fingerprints(_env_manifest("prod_derived", "prod"))
    parent_changed = compute_manifest_fingerprints(
        _env_manifest("prod_derived", "prod", parent_sql="select 3 as id")
    )
    assert parent_changed["model.p.child"].fingerprint != base["model.p.child"].fingerprint

    seed_changed = _env_manifest("prod_derived", "prod")
    seed_changed["nodes"]["seed.p.rates"]["checksum"]["checksum"] = "bbb222"
    changed = compute_manifest_fingerprints(seed_changed)
    assert changed["model.p.child"].fingerprint != base["model.p.child"].fingerprint


def test_dependency_qualifiers_only_rewrite_three_part_names() -> None:
    sql = "select o.orders, x.orders from `p`.`ds`.`orders` as o join p.ds.orders as x on true"
    out = normalize_sql(sql, dependency_identifiers={"orders"}, use_ast=False)
    # Two-part `alias.column` references keep their alias, so changing it changes the hash.
    assert "o.orders, x.orders" in out
    assert out.count("__DBT_VIRTUAL_REF__.orders") == 2


def test_incremental_fingerprint_follows_its_macros_and_a_table_does_not_need_them() -> None:
    """`dbt compile` leaves the `is_incremental()` branch out, so its macros are only visible in the manifest."""

    def _fps(body: str, materialized: str) -> str:
        node = _make_node(materialized=materialized, raw_code="select 1 {% if x %}{{ keep() }}{% endif %}")
        macros = {
            "macro.test.keep": {"name": "keep", "macro_sql": "{% macro keep() %}{{ inner() }}{% endmacro %}"},
            "macro.test.inner": {"name": "inner", "macro_sql": body},
        }
        return compute_manifest_fingerprints({"nodes": {node["unique_id"]: node}, "macros": macros})[
            node["unique_id"]
        ].fingerprint

    one, two = "{% macro inner() %}1{% endmacro %}", "{% macro inner() %}2{% endmacro %}"
    assert _fps(one, "incremental") != _fps(two, "incremental")
    assert _fps(one, "table") == _fps(two, "table")


@pytest.mark.parametrize(
    ("raw_code", "config", "macro"),
    [
        ("select 1 {{ adapter.dispatch('keep', 't')() }}", {}, "bigquery__keep"),
        ("select 1 {{ adapter.dispatch(macro_name='keep', macro_namespace='t')() }}", {}, "bigquery__keep"),
        ("select 1 {{ adapter.dispatch(macro_namespace='t', macro_name='keep')() }}", {}, "bigquery__keep"),
        ("select 1", {"post-hook": [{"sql": "{{ keep() }}"}]}, "keep"),
        ("select 1", {"incremental_strategy": "keep_new"}, "get_incremental_keep_new_sql"),
    ],
    ids=["dispatch", "dispatch by keyword", "dispatch, namespace first", "hook", "custom strategy"],
)
def test_incremental_fingerprint_follows_macros_its_sql_does_not_name(raw_code: str, config: dict, macro: str) -> None:
    def _fp(body: str) -> str:
        node = _make_node(materialized="incremental", raw_code=raw_code)
        node["config"].update(config)
        macros = {f"macro.test.{macro}": {"name": macro, "macro_sql": body}}
        return compute_manifest_fingerprints({"nodes": {node["unique_id"]: node}, "macros": macros})[
            node["unique_id"]
        ].fingerprint

    assert _fp("one") != _fp("two")
