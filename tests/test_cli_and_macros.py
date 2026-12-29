from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import jinja2
import pytest

from dbt_virtual.cli import _load_state_file, main
from dbt_virtual.fingerprint import compute_manifest_fingerprints
from dbt_virtual.planner import (
    classify_plan_actions,
    compute_dbt_select_for_build,
    diff_manifests,
    diff_model_columns,
)


def _sample_manifest() -> dict:
    return {
        "nodes": {
            "model.pkg.events_base": {
                "unique_id": "model.pkg.events_base",
                "name": "events_base",
                "alias": "events_base",
                "resource_type": "model",
                "schema": "core_prod",
                "compiled_code": "SELECT customer_id, dt FROM raw.events",
                "raw_code": "SELECT customer_id, dt FROM {{ source('raw', 'events') }}",
                "config": {
                    "materialized": "incremental",
                    "virtual_env": False,
                },
                "depends_on": {"nodes": []},
            },
            "model.pkg.orders_metrics": {
                "unique_id": "model.pkg.orders_metrics",
                "name": "orders_metrics",
                "alias": "orders_metrics",
                "resource_type": "model",
                "schema": "analytics_staging",
                "compiled_code": (
                    "SELECT customer_id, COUNT(*) AS orders "
                    "FROM `proj.core_prod.events_base` GROUP BY 1"
                ),
                "raw_code": (
                    "SELECT customer_id, COUNT(*) AS orders "
                    "FROM {{ ref('events_base') }} GROUP BY 1"
                ),
                "config": {
                    "materialized": "incremental",
                    "incremental_strategy": "insert_overwrite",
                    "partition_by": {"field": "dt", "data_type": "date"},
                    "cluster_by": ["customer_id"],
                    "virtual_env": True,
                },
                "columns": {
                    "customer_id": {"name": "customer_id", "data_type": "STRING"},
                    "orders": {"name": "orders", "data_type": "INT64"},
                },
                "depends_on": {"nodes": ["model.pkg.events_base"]},
            },
            "model.pkg.udf_dimension_key": {
                "unique_id": "model.pkg.udf_dimension_key",
                "name": "udf_dimension_key",
                "alias": "udf_dimension_key",
                "resource_type": "model",
                "schema": "analytics_staging",
                "compiled_code": "CASE dim WHEN 'store' THEN ['s1'] ELSE [] END",
                "raw_code": "CASE dim WHEN 'store' THEN ['s1'] ELSE [] END",
                "config": {
                    "materialized": "function",
                    "parameters": "dim STRING",
                    "returns": "ARRAY<STRING>",
                    "virtual_env": True,
                },
                "depends_on": {"nodes": []},
            },
            "model.pkg.tvf_orders_report": {
                "unique_id": "model.pkg.tvf_orders_report",
                "name": "tvf_orders_report",
                "alias": "tvf_orders_report",
                "resource_type": "model",
                "schema": "analytics_staging",
                "compiled_code": (
                    "SELECT customer_id, orders "
                    "FROM `proj.analytics_staging.orders_metrics`"
                ),
                "raw_code": (
                    "SELECT customer_id, orders "
                    "FROM {{ tvf_test_ref('orders_metrics') }}"
                ),
                "config": {
                    "materialized": "table_function",
                    "parameters": "start_dt DATE, end_dt DATE",
                    "virtual_env": True,
                },
                "depends_on": {
                    "nodes": [
                        "model.pkg.orders_metrics",
                        "model.pkg.udf_dimension_key",
                    ]
                },
            },
        }
    }


def test_cli_plan_json_and_text(tmp_path: Path, capsys) -> None:
    target_dir = tmp_path / "target"
    target_dir.mkdir(parents=True)
    (target_dir / "manifest.json").write_text(
        json.dumps(_sample_manifest()), encoding="utf-8"
    )

    rc = main(
        [
            "--project-dir",
            str(tmp_path),
            "plan",
            "--env",
            "staging",
            "--skip-compile",
            "--known-schema",
            "analytics_staging",
            "--format",
            "json",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["environment"] == "staging"
    assert out["total_virtual_nodes"] == 3
    assert out["action_counts"] == {"FULL_BUILD": 1, "ROUTINE_DEPLOY": 2}
    fp_file = tmp_path / ".dbt_virtual" / "fingerprints.json"
    assert fp_file.exists()
    fp_data = json.loads(fp_file.read_text(encoding="utf-8"))
    assert set(fp_data["by_name"].keys()) == {
        "orders_metrics",
        "udf_dimension_key",
        "tvf_orders_report",
    }

    # Text format output
    rc_txt = main(
        [
            "--project-dir",
            str(tmp_path),
            "plan",
            "--env",
            "staging",
            "--skip-compile",
            "--format",
            "text",
        ]
    )
    assert rc_txt == 0
    txt_out = capsys.readouterr().out
    assert "orders_metrics" in txt_out
    assert "tvf_orders_report" in txt_out
    assert "FULL_BUILD" in txt_out


def test_cli_status_writes_exported_state_json(tmp_path: Path, capsys) -> None:
    state = {
        "env": "staging",
        "base_env": "prod",
        "env_state": {"orders_metrics": "fp123"},
        "base_env_state": {"orders_metrics": "fp000"},
        "existing_physical_tables": ["orders_metrics__fp123"],
    }
    marker_output = f"DBT_VIRTUAL_STATE_JSON:{json.dumps(state)}\n"
    completed = subprocess.CompletedProcess(args=["dbt"], returncode=0, stdout=marker_output, stderr="")
    output_path = tmp_path / "target" / "state.json"

    with patch("dbt_virtual.cli.subprocess.run", return_value=completed) as run:
        rc = main(
            [
                "--project-dir",
                str(tmp_path),
                "status",
                "--env",
                "staging",
                "--base-env",
                "prod",
                "--output",
                "target/state.json",
            ]
        )

    assert rc == 0
    assert run.call_args.kwargs["cwd"] == tmp_path
    assert run.call_args.kwargs["capture_output"] is True
    assert json.loads(output_path.read_text(encoding="utf-8")) == state
    assert "DBT_VIRTUAL_STATE_JSON:" in capsys.readouterr().out

    missing_output_path = tmp_path / "missing.json"
    no_marker = subprocess.CompletedProcess(args=["dbt"], returncode=0, stdout="dbt completed\n", stderr="")
    with patch("dbt_virtual.cli.subprocess.run", return_value=no_marker):
        rc_missing = main(
            ["--project-dir", str(tmp_path), "status", "--output", str(missing_output_path)]
        )
    assert rc_missing == 1
    assert not missing_output_path.exists()

    failed = subprocess.CompletedProcess(args=["dbt"], returncode=17, stdout="", stderr="dbt failed")
    with patch("dbt_virtual.cli.subprocess.run", return_value=failed):
        rc_failed = main(
            ["--project-dir", str(tmp_path), "status", "--output", str(missing_output_path)]
        )
    assert rc_failed == 17
    assert not missing_output_path.exists()


def test_planner_reuse_and_seed_incremental_classification(tmp_path: Path) -> None:
    manifest = _sample_manifest()
    fps = compute_manifest_fingerprints(manifest, known_schemas=["analytics_staging"])
    orders_fp = fps["model.pkg.orders_metrics"].fingerprint
    udf_fp = fps["model.pkg.udf_dimension_key"].fingerprint
    tvf_fp = fps["model.pkg.tvf_orders_report"].fingerprint

    # Case 1: All fingerprints already active in target env -> 100% REUSE
    all_reuse = classify_plan_actions(
        fps,
        env_state={
            "orders_metrics": orders_fp,
            "udf_dimension_key": udf_fp,
            "tvf_orders_report": tvf_fp,
        },
    )
    assert all(a.action == "REUSE" for a in all_reuse.values())
    to_build, reused = compute_dbt_select_for_build(all_reuse)
    assert to_build == []
    assert reused == {"orders_metrics": orders_fp}

    # Case 2: Base environment (prod) has an older fingerprint for orders_metrics -> SEED_INCREMENTAL
    seed_inc = classify_plan_actions(
        fps,
        env_state={},
        base_env_state={"orders_metrics": "old000111222"},
    )
    assert seed_inc["model.pkg.orders_metrics"].action == "SEED_INCREMENTAL"
    assert seed_inc["model.pkg.orders_metrics"].base_fingerprint == "old000111222"

    # An explicit empty catalog snapshot disproves the stale base pointer; there is nothing to seed.
    stale_base = classify_plan_actions(
        fps,
        env_state={},
        base_env_state={"orders_metrics": "old000111222"},
        existing_physical_tables=set(),
    )
    assert stale_base["model.pkg.orders_metrics"].action == "FULL_BUILD"

    stale_target = classify_plan_actions(
        fps,
        env_state={"orders_metrics": orders_fp},
        existing_physical_tables=set(),
    )
    assert stale_target["model.pkg.orders_metrics"].action == "FULL_BUILD"


def test_state_file_without_catalog_snapshot_keeps_pointer_assumption(tmp_path: Path) -> None:
    state_path = tmp_path / "state.json"
    state_path.write_text(json.dumps({"base_env_state": {"orders_metrics": "oldfp"}}))

    _, base_state, existing_tables, registered = _load_state_file(str(state_path))
    assert registered is None

    assert base_state == {"orders_metrics": "oldfp"}
    assert existing_tables is None


def test_cli_build_skips_dbt_when_all_models_reused(tmp_path: Path, capsys) -> None:
    manifest = _sample_manifest()
    fps = compute_manifest_fingerprints(manifest)
    target_dir = tmp_path / "target"
    target_dir.mkdir(parents=True)
    (target_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    state_file = tmp_path / "state.json"
    state_file.write_text(
        json.dumps(
            {
                "env_state": {
                    "orders_metrics": fps["model.pkg.orders_metrics"].fingerprint,
                    "udf_dimension_key": fps["model.pkg.udf_dimension_key"].fingerprint,
                    "tvf_orders_report": fps["model.pkg.tvf_orders_report"].fingerprint,
                }
            }
        ),
        encoding="utf-8",
    )

    recorded_cmds: list[list[str]] = []

    def fake_run_dbt(args: list[str], project_dir: Path) -> int:
        recorded_cmds.append(args)
        return 0

    with patch("dbt_virtual.cli._run_dbt", side_effect=fake_run_dbt):
        rc = main(
            [
                "--project-dir",
                str(tmp_path),
                "build",
                "--env",
                "staging",
                "--skip-compile",
                "--state-file",
                str(state_file),
            ]
        )
    assert rc == 0
    # One `run-operation virtual_finalize_plan` (REUSE sync + snapshot); `dbt build` is skipped!
    assert len(recorded_cmds) == 1
    assert recorded_cmds[0][:2] == ["run-operation", "virtual_finalize_plan"]
    assert "zero compute" in capsys.readouterr().out


def test_cli_build_skips_unscoped_dbt_build_for_empty_and_reused_routine_plans(
    tmp_path: Path, capsys
) -> None:
    sample = _sample_manifest()
    routine = sample["nodes"]["model.pkg.udf_dimension_key"]
    routine_manifest = {"nodes": {routine["unique_id"]: routine}}
    routine_fp = compute_manifest_fingerprints(routine_manifest)[routine["unique_id"]].fingerprint
    nonvirtual = sample["nodes"]["model.pkg.events_base"]
    empty_virtual_manifest = {"nodes": {nonvirtual["unique_id"]: nonvirtual}}
    cases = [
        (empty_virtual_manifest, None),
        (routine_manifest, {"env_state": {routine["name"]: routine_fp}}),
    ]
    recorded_cmds: list[list[str]] = []

    def fake_run_dbt(args: list[str], project_dir: Path) -> int:
        recorded_cmds.append(args)
        return 0

    with patch("dbt_virtual.cli._run_dbt", side_effect=fake_run_dbt):
        for index, (manifest, state) in enumerate(cases):
            project_dir = tmp_path / str(index)
            target_dir = project_dir / "target"
            target_dir.mkdir(parents=True)
            (target_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            args = ["--project-dir", str(project_dir), "build", "--skip-compile"]
            if state is not None:
                state_path = project_dir / "state.json"
                state_path.write_text(json.dumps(state), encoding="utf-8")
                args.extend(["--state-file", str(state_path)])
            assert main(args) == 0

    assert recorded_cmds == []
    assert capsys.readouterr().out.count("No planned models require a build.") == 2


def test_cli_build_selects_planned_virtual_nodes_without_reuse(tmp_path: Path) -> None:
    target_dir = tmp_path / "target"
    target_dir.mkdir(parents=True)
    (target_dir / "manifest.json").write_text(
        json.dumps(_sample_manifest()), encoding="utf-8"
    )
    recorded_cmds: list[list[str]] = []

    def fake_run_dbt(args: list[str], project_dir: Path) -> int:
        recorded_cmds.append(args)
        return 0

    with patch("dbt_virtual.cli._run_dbt", side_effect=fake_run_dbt):
        rc = main(
            [
                "--project-dir",
                str(tmp_path),
                "build",
                "--env",
                "staging",
                "--skip-compile",
            ]
        )

    assert rc == 0
    assert len(recorded_cmds) == 1
    build_args = recorded_cmds[0]
    selected = build_args[build_args.index("--select") + 1].split()
    assert set(selected) == {"orders_metrics", "udf_dimension_key", "tvf_orders_report"}
    assert "events_base" not in selected


def test_cli_build_promote_rollback_gc_init_drop_subcommands(tmp_path: Path) -> None:
    target_dir = tmp_path / "target"
    target_dir.mkdir(parents=True)
    (target_dir / "manifest.json").write_text(
        json.dumps(_sample_manifest()), encoding="utf-8"
    )

    recorded_cmds: list[list[str]] = []

    def fake_run_dbt(args: list[str], project_dir: Path) -> int:
        recorded_cmds.append(args)
        return 0

    # `--select` is resolved with `dbt ls` (not available here): `+orders_metrics` matches itself.
    with (
        patch("dbt_virtual.cli._run_dbt", side_effect=fake_run_dbt),
        patch("dbt_virtual.cli._selected_model_names", return_value={"orders_metrics"}),
    ):
        assert (
            main(
                [
                    "--project-dir",
                    str(tmp_path),
                    "build",
                    "--env",
                    "staging",
                    "--release",
                    "v2026.10.27",
                    "--select",
                    "+orders_metrics",
                    "--start",
                    "2026-10-01",
                    "--end",
                    "2026-10-27",
                    "--full-refresh",
                    "--skip-compile",
                ]
            )
            == 0
        )
        assert (
            main(
                [
                    "--project-dir",
                    str(tmp_path),
                    "promote",
                    "--from",
                    "staging",
                    "--to",
                    "prod",
                    "--release",
                    "v2026.10.27",
                    "--skip-compile",
                ]
            )
            == 0
        )
        assert (
            main(
                [
                    "--project-dir",
                    str(tmp_path),
                    "rollback",
                    "--env",
                    "prod",
                    "--to-release",
                    "v2026.10.26",
                ]
            )
            == 0
        )
        assert (
            main(
                [
                    "--project-dir",
                    str(tmp_path),
                    "init-env",
                    "--env",
                    "pr_123",
                    "--from",
                    "prod",
                ]
            )
            == 0
        )
        assert (
            main(
                [
                    "--project-dir",
                    str(tmp_path),
                    "drop-env",
                    "--env",
                    "pr_123",
                ]
            )
            == 0
        )
        assert (
            main(
                [
                    "--project-dir",
                    str(tmp_path),
                    "gc",
                    "--dry-run",
                    "--retention-releases",
                    "3",
                    "--retention-days",
                    "14",
                ]
            )
            == 0
        )
        assert (
            main(
                [
                    "--project-dir",
                    str(tmp_path),
                    "audit",
                    "--from",
                    "staging",
                    "--to",
                    "prod",
                    "--release",
                    "v2026.10.27",
                    "--max-row-drop-pct",
                    "15.0",
                ]
            )
            == 0
        )
        assert (
            main(
                [
                    "--project-dir",
                    str(tmp_path),
                    "status",
                    "--env",
                    "staging",
                    "--base-env",
                    "prod",
                ]
            )
            == 0
        )

    assert len(recorded_cmds) == 8
    build_cmd = recorded_cmds[0]
    assert build_cmd[:3] == ["build", "--target", "staging"]
    assert "--full-refresh" in build_cmd
    vars_payload = json.loads(build_cmd[build_cmd.index("--vars") + 1])
    assert vars_payload["_dbt_virtual_env"] == "staging"
    assert vars_payload["_dbt_virtual_release"] == "v2026.10.27"
    assert vars_payload["_dbt_virtual_start"] == "2026-10-01"
    assert vars_payload["_dbt_virtual_end"] == "2026-10-27"
    assert "orders_metrics" in vars_payload["_dbt_virtual_fps"]

    # A release build records the whole environment in the release (done by the build's own
    # on-run-end hook, not a second dbt invocation), so promote/rollback of that release do not
    # demote models the build reused or did not select.
    assert vars_payload["_dbt_virtual_snapshot"] is True

    assert recorded_cmds[1][:2] == ["run-operation", "virtual_promote"]
    assert recorded_cmds[2][:2] == ["run-operation", "virtual_rollback"]
    assert recorded_cmds[3][:2] == ["run-operation", "virtual_init_env"]
    assert recorded_cmds[4][:2] == ["run-operation", "virtual_drop_env"]
    assert recorded_cmds[5][:2] == ["run-operation", "virtual_gc"]
    assert recorded_cmds[6][:2] == ["run-operation", "virtual_audit"]
    assert recorded_cmds[7][:2] == ["run-operation", "virtual_export_state"]


def test_schema_diff_and_cli_diff_subcommand(tmp_path: Path, capsys) -> None:
    d_non_breaking = diff_model_columns(
        "orders_metrics",
        {"customer_id": "STRING", "orders": "INT64"},
        {"customer_id": "STRING", "orders": "INT64", "revenue": "NUMERIC"},
    )
    assert d_non_breaking.classification == "NON_BREAKING"

    # Compatible type widening (INT64 -> FLOAT64, matching SQLMesh BigQuery SCHEMA_DIFFER_KWARGS) is NON_BREAKING
    d_widened = diff_model_columns(
        "orders_metrics",
        {"customer_id": "STRING", "orders": "INT64"},
        {"customer_id": "STRING", "orders": "FLOAT64"},
    )
    assert d_widened.classification == "NON_BREAKING"
    assert d_widened.changes[0].change_type == "TYPE_WIDENED"

    # Incompatible narrowing / type change (FLOAT64 -> INT64 or STRING -> INT64) is BREAKING
    d_breaking = diff_model_columns(
        "orders_metrics",
        {"customer_id": "STRING", "orders": "FLOAT64"},
        {"customer_id": "STRING", "orders": "INT64"},
    )
    assert d_breaking.classification == "BREAKING"

    base_manifest = _sample_manifest()
    target_manifest = _sample_manifest()
    # Drop `orders` column in target manifest -> BREAKING
    target_manifest["nodes"]["model.pkg.orders_metrics"]["columns"] = {
        "customer_id": {"name": "customer_id", "data_type": "STRING"}
    }
    target_manifest["nodes"]["model.pkg.orders_metrics"]["compiled_code"] = (
        "SELECT customer_id FROM `proj.core_prod.events_base`"
    )

    diffs = diff_manifests(base_manifest, target_manifest)
    assert len(diffs) == 1
    assert diffs[0].classification == "BREAKING"

    base_path = tmp_path / "base_manifest.json"
    target_dir = tmp_path / "target"
    target_dir.mkdir(parents=True)
    target_path = target_dir / "manifest.json"
    base_path.write_text(json.dumps(base_manifest), encoding="utf-8")
    target_path.write_text(json.dumps(target_manifest), encoding="utf-8")

    rc = main(
        [
            "--project-dir",
            str(tmp_path),
            "diff",
            "--base-manifest",
            str(base_path),
            "--fail-on-breaking",
            "--format",
            "json",
        ]
    )
    assert rc == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["has_breaking_changes"] is True
    assert payload["diffs"][0]["classification"] == "BREAKING"


def test_schema_diff_uses_sql_projections_when_manifest_columns_are_partial() -> None:
    base_manifest = _sample_manifest()
    target_manifest = _sample_manifest()
    model_uid = "model.pkg.orders_metrics"
    # Only customer_id is documented; orders is present in the compiled query but undocumented.
    partial_columns = {"customer_id": {"name": "customer_id", "data_type": "STRING"}}
    base_manifest["nodes"][model_uid]["columns"] = partial_columns
    target_manifest["nodes"][model_uid]["columns"] = partial_columns
    target_manifest["nodes"][model_uid]["compiled_code"] = (
        "SELECT customer_id FROM `proj.core_prod.events_base`"
    )

    diffs = diff_manifests(base_manifest, target_manifest)

    orders_diff = next(diff for diff in diffs if diff.model_name == "orders_metrics")
    assert orders_diff.classification == "BREAKING"
    assert any(
        change.column == "orders" and change.change_type == "DROPPED"
        for change in orders_diff.changes
    )

    stale_base = _sample_manifest()
    stale_target = _sample_manifest()
    # Even if docs still mention `orders`, the compiled projection is the current query shape.
    stale_target["nodes"][model_uid]["compiled_code"] = (
        "SELECT customer_id FROM `proj.core_prod.events_base`"
    )
    stale_diffs = diff_manifests(stale_base, stale_target)
    stale_orders_diff = next(diff for diff in stale_diffs if diff.model_name == "orders_metrics")
    assert stale_orders_diff.classification == "BREAKING"
    assert any(change.column == "orders" and change.change_type == "DROPPED" for change in stale_orders_diff.changes)


def test_schema_diff_keeps_documented_columns_when_query_projects_wildcard() -> None:
    base_manifest = _sample_manifest()
    target_manifest = _sample_manifest()
    target_manifest["nodes"]["model.pkg.orders_metrics"]["compiled_code"] = (
        "SELECT *, 1 AS new_column FROM `proj.core_prod.events_base`"
    )

    diffs = diff_manifests(base_manifest, target_manifest)

    assert not any(diff.model_name == "orders_metrics" for diff in diffs)


def test_schema_diff_reports_removed_model_as_breaking() -> None:
    base_manifest = _sample_manifest()
    target_manifest = _sample_manifest()
    del target_manifest["nodes"]["model.pkg.orders_metrics"]

    diffs = diff_manifests(base_manifest, target_manifest)

    assert len(diffs) == 1
    assert diffs[0].model_name == "orders_metrics"
    assert diffs[0].removed is True
    assert diffs[0].classification == "BREAKING"
    assert diffs[0].to_dict()["removed"] is True


def test_cycle_detection_in_manifest() -> None:
    manifest = {
        "nodes": {
            "model.pkg.a": {
                "unique_id": "model.pkg.a",
                "name": "a",
                "resource_type": "model",
                "config": {"virtual_env": True},
                "depends_on": {"nodes": ["model.pkg.b"]},
            },
            "model.pkg.b": {
                "unique_id": "model.pkg.b",
                "name": "b",
                "resource_type": "model",
                "config": {"virtual_env": True},
                "depends_on": {"nodes": ["model.pkg.a"]},
            },
        }
    }
    try:
        compute_manifest_fingerprints(manifest)
        raise AssertionError("Expected ValueError on cycle")
    except ValueError as exc:
        assert "Cycle detected" in str(exc)


def test_jinja_sql_macros_parse_cleanly() -> None:
    """Verify all SQL macro files have balanced Jinja blocks and valid template structure."""
    repo = Path(__file__).resolve().parent.parent
    macros_dir = repo / "macros"
    sql_files = list(macros_dir.rglob("*.sql"))
    assert len(sql_files) >= 8

    env = jinja2.Environment(extensions=["jinja2.ext.do"])
    for sql_file in sql_files:
        text = sql_file.read_text(encoding="utf-8")
        # Materializations use dbt's custom {% materialization ... %} tag; replace with a block to verify Jinja balance
        sanitized = text.replace("{% materialization ", "{% block mat_").replace(
            "{% endmaterialization %}", "{% endblock %}"
        )
        sanitized = re.sub(
            r"\{%\s*block\s+mat_(\w+),\s*adapter='([^']+)'\s*%\}",
            r"{% block mat_\1_\2 %}",
            sanitized,
        )
        sanitized = re.sub(
            r"\{%\s*block\s+mat_(\w+),\s*default\s*%\}",
            r"{% block mat_\1_default %}",
            sanitized,
        )
        env.parse(sanitized)


def test_cli_build_seeds_incremental_clones_in_the_build_run_start_hook(tmp_path: Path) -> None:
    """dbt's incremental materialization loads `existing_relation` before model pre-hooks run, so
    SEED_INCREMENTAL clones must exist before the models run: `dbt_virtual.run_start()` (the
    package's on-run-start hook) seeds the selected ones because the CLI sets `_dbt_virtual_seeded`."""
    manifest = _sample_manifest()
    target_dir = tmp_path / "target"
    target_dir.mkdir(parents=True)
    (target_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    state_file = tmp_path / "state.json"
    state_file.write_text(
        json.dumps({"base_env_state": {"orders_metrics": "old000111222"}}), encoding="utf-8"
    )

    recorded_cmds: list[list[str]] = []

    def fake_run_dbt(args: list[str], project_dir: Path) -> int:
        recorded_cmds.append(args)
        return 0

    with patch("dbt_virtual.cli._run_dbt", side_effect=fake_run_dbt):
        rc = main(
            [
                "--project-dir", str(tmp_path), "build", "--env", "staging",
                "--skip-compile", "--state-file", str(state_file),
            ]
        )
    assert rc == 0
    # No separate seed `run-operation` (each one parses the whole project).
    assert [cmd[0] for cmd in recorded_cmds] == ["build"]
    build_cmd = recorded_cmds[0]
    assert build_cmd[build_cmd.index("--target") + 1] == "staging"
    assert json.loads(build_cmd[build_cmd.index("--vars") + 1])["_dbt_virtual_seeded"] == []


def test_cli_build_target_vars_and_defer_are_separate_from_env(tmp_path: Path) -> None:
    """CI builds env pr_42 with profile target `ci`, extra window vars, and --defer/--state."""
    target_dir = tmp_path / "target"
    target_dir.mkdir(parents=True)
    (target_dir / "manifest.json").write_text(json.dumps(_sample_manifest()), encoding="utf-8")
    recorded: list[list[str]] = []

    def fake_run_dbt(args: list[str], project_dir: Path) -> int:
        recorded.append(args)
        return 0

    with patch("dbt_virtual.cli._run_dbt", side_effect=fake_run_dbt):
        rc = main(
            [
                "--project-dir", str(tmp_path), "build", "--env", "pr_42", "--target", "ci",
                "--vars", json.dumps({"enable_prod_hooks": False, "_dbt_virtual_env": "spoofed"}),
                "--defer", "--state", "/tmp/prodstate", "--defer-state", "/tmp/deferstate", "--skip-compile",
                "--indirect-selection", "cautious", "--fail-fast",
            ]
        )
    assert rc == 0
    build_cmd = next(cmd for cmd in recorded if cmd[0] == "build")
    assert build_cmd[build_cmd.index("--target") + 1] == "ci"
    assert "--defer" in build_cmd and build_cmd[build_cmd.index("--state") + 1] == "/tmp/prodstate"
    assert build_cmd[build_cmd.index("--defer-state") + 1] == "/tmp/deferstate"
    assert build_cmd[build_cmd.index("--indirect-selection") + 1] == "cautious" and "--fail-fast" in build_cmd
    build_vars = json.loads(build_cmd[build_cmd.index("--vars") + 1])
    assert build_vars["enable_prod_hooks"] is False
    # dbt-virtual's own vars cannot be overridden by --vars.
    assert build_vars["_dbt_virtual_env"] == "pr_42"


def test_cli_operations_pass_the_requested_target(tmp_path: Path) -> None:
    """promote/rollback/status/gc used the profile's default target (prod in some projects)."""
    recorded: list[list[str]] = []

    def fake_run_dbt_cmd(args, **_kwargs):
        recorded.append(list(args))
        return subprocess.CompletedProcess(args, 0)

    with patch("dbt_virtual.cli.subprocess.run", side_effect=fake_run_dbt_cmd):
        assert main(["--project-dir", str(tmp_path), "gc", "--dry-run", "--target", "ci"]) == 0
        assert main(["--project-dir", str(tmp_path), "drop-env", "--env", "pr_1", "--target", "ci"]) == 0
    assert all(cmd[cmd.index("--target") + 1] == "ci" for cmd in recorded)


@pytest.mark.parametrize("command", [["status", "--output", "state.json"], ["diff-data"]], ids=["status", "diff-data"])
def test_commands_that_capture_output_find_dbt_without_path_and_keep_the_target(
    tmp_path: Path, command: list[str]
) -> None:
    """`status --output` ran on the profile's default target, whatever `--target` said."""
    done = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="")
    with (
        patch("dbt_virtual.cli.shutil.which", return_value=None),
        patch("dbt_virtual.cli.subprocess.run", return_value=done) as run,
    ):
        assert main(["--project-dir", str(tmp_path), *command, "--target", "ci"]) == 1
    called = run.call_args.args[0]
    assert called[:3] == [sys.executable, "-m", "dbt.cli.main"]
    assert called[called.index("--target") + 1] == "ci"
