"""`vars.dbt_virtual.virtual_materializations` limits which flagged models are virtualized.

The macros and the Python CLI read the same var; a disagreement would fingerprint a node that dbt
does not route, or the reverse. Run through real dbt-core + dbt-duckdb.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from dbt_virtual.cli import _virtual_materializations
from dbt_virtual.fingerprint import is_virtual_node, set_virtual_materializations
from tests.test_dbt_duckdb_regressions import PROJECT_YML, Project
from tests.test_macros_execution import MacroTestHarness

LIMITED_YML = PROJECT_YML.replace(
    '    base_environment: "prod"\n',
    '    base_environment: "prod"\n    virtual_materializations: ["table", "incremental"]\n',
)
assert LIMITED_YML != PROJECT_YML

MODELS = {
    "t": "{{ config(materialized='table') }}\nselect 1 as x\n",
    "v": "{{ config(materialized='view') }}\nselect x from {{ ref('t') }}\n",
}


def _node(materialized: str) -> dict:
    return {"resource_type": "model", "config": {"materialized": materialized, "virtual_env": True}}


@pytest.fixture(autouse=True)
def _reset_limit():
    yield
    set_virtual_materializations(None)


def test_python_limit() -> None:
    assert is_virtual_node(_node("view"))
    set_virtual_materializations(["TABLE", "incremental"])
    assert is_virtual_node(_node("table"))
    assert not is_virtual_node(_node("view"))


@pytest.mark.parametrize("limit", [None, [], ["table"], ["Table", "incremental"]])
@pytest.mark.parametrize("materialized", ["table", "incremental", "view", "table_function", "TABLE"])
def test_macro_and_python_agree(limit: list[str] | None, materialized: str) -> None:
    package_vars = {} if limit is None else {"virtual_materializations": limit}
    harness = MacroTestHarness(vars_dict={"dbt_virtual": package_vars})
    set_virtual_materializations(limit)

    assert str(harness.call_macro("is_virtual_node", _node(materialized))) == str(
        is_virtual_node(_node(materialized))
    )


def test_var_is_read_from_cli_vars_then_project(tmp_path: Path) -> None:
    (tmp_path / "dbt_project.yml").write_text(LIMITED_YML, encoding="utf-8")
    assert _virtual_materializations(tmp_path, {}) == ["table", "incremental"]
    override = {"dbt_virtual": {"virtual_materializations": ["table"]}}
    assert _virtual_materializations(tmp_path, override) == ["table"]
    assert _virtual_materializations(tmp_path / "missing", {}) is None


@pytest.mark.parametrize("value", ["table", "{{ x }}", ["{{ x }}"], [1]])
def test_bad_value_is_refused(tmp_path: Path, value: object) -> None:
    with pytest.raises(SystemExit):
        _virtual_materializations(tmp_path, {"dbt_virtual": {"virtual_materializations": value}})


@pytest.mark.parametrize("value", ["table", "{{ x }}", ["{{ x }}"], [1]])
def test_macro_refuses_a_bad_value(value: object) -> None:
    harness = MacroTestHarness(vars_dict={"dbt_virtual": {"virtual_materializations": value}})
    with pytest.raises(Exception, match="virtual_materializations"):
        harness.call_macro("is_virtual_node", _node("table"))


def test_limiting_after_a_release_keeps_the_excluded_view(tmp_path: Path) -> None:
    """Before the fix, promote and rollback dropped a view whose old registry row was now excluded."""
    proj = Project(tmp_path, MODELS)
    proj.build("staging", "r1")
    proj.operation("virtual_promote", {"from_env": "staging", "to_env": "prod", "release_id": "r1"})

    (proj.dir / "dbt_project.yml").write_text(LIMITED_YML, encoding="utf-8")
    proj.write_models({"t": "{{ config(materialized='table') }}\nselect 3 as x\n"})
    proj.build("staging", "r2")
    proj.operation("virtual_promote", {"from_env": "staging", "to_env": "prod", "release_id": "r2"})
    assert proj.relations("analytics") == [("t", "VIEW"), ("v", "VIEW")]

    proj.operation("virtual_rollback", {"env": "prod"})
    assert proj.relations("analytics") == [("t", "VIEW"), ("v", "VIEW")]
    assert proj.query("select x from analytics.t") == [(1,)]
    pointers = proj.query("select model_name from analytics_physical._environments where environment = 'prod'")
    assert pointers == [("t",)]


def test_excluded_table_keeps_its_pointer_and_is_not_audited(tmp_path: Path) -> None:
    """The prod view still reads the old physical table, so `gc` must keep seeing it referenced."""
    models = {"t": MODELS["t"], "i": "{{ config(materialized='incremental') }}\nselect 2 as x\n"}
    proj = Project(tmp_path, models)
    proj.build("staging", "r1")
    proj.operation("virtual_promote", {"from_env": "staging", "to_env": "prod", "release_id": "r1"})

    # r2 carries an empty `t`: the audit and the data diff would both refuse it, were it not excluded.
    proj.write_models({"t": "{{ config(materialized='table') }}\nselect 1 as x where 1 = 0\n"})
    proj.build("staging", "r2")
    yml = LIMITED_YML.replace('["table", "incremental"]', '["incremental"]')
    (proj.dir / "dbt_project.yml").write_text(yml, encoding="utf-8")
    proj.operation(
        "virtual_promote",
        {
            "from_env": "staging",
            "to_env": "prod",
            "release_id": "r2",
            "audit": True,
            "data_diff": True,
            "data_diff_max_mismatch_pct": 0,
        },
    )

    assert proj.relations("analytics") == [("i", "VIEW"), ("t", "VIEW")]
    pointers = "select model_name from analytics_physical._environments where environment = 'prod' order by 1"
    assert proj.query(pointers) == [("i",), ("t",)]


def test_release_with_every_row_excluded_is_not_refused_as_unsealed(tmp_path: Path) -> None:
    proj = Project(tmp_path, {"t": MODELS["t"]})
    proj.build("staging", "r1")
    yml = LIMITED_YML.replace('["table", "incremental"]', '["incremental"]')
    (proj.dir / "dbt_project.yml").write_text(yml, encoding="utf-8")

    proj.operation(
        "virtual_promote",
        {"from_env": "staging", "to_env": "prod", "release_id": "r1", "require_sealed": True},
    )

    assert proj.relations("analytics") == []


def test_unlisted_materializations_deploy_as_usual(tmp_path: Path) -> None:
    """Limit to incremental: the flagged table stays a table in the environment schema."""
    yml = LIMITED_YML.replace('["table", "incremental"]', '["incremental"]')
    models = {**MODELS, "i": "{{ config(materialized='incremental') }}\nselect 2 as x\n"}
    proj = Project(tmp_path, models, project_yml=yml)

    fps = proj.build("staging", "r1")

    assert sorted(fps) == ["i"]
    physical = [n for n, _ in proj.relations("analytics_physical") if not n.startswith("_")]
    assert physical == [f"i__{fps['i']}"]
    kinds = dict(proj.relations("analytics_staging"))
    assert sorted(kinds) == ["i", "t", "v"]
    assert kinds["t"] == "BASE TABLE"
    assert proj.query("select x from analytics_staging.v") == [(1,)]
