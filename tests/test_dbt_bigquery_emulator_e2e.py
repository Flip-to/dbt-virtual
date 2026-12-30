"""dbt-virtual lifecycle on real dbt-core + dbt-bigquery against a BigQuery emulator.

Until now dbt never ran on the BigQuery dialect in CI: `scripts/run_emulator_e2e.py` renders the
macros in a Python harness. Here every command is the real thing: `dbt-virtual plan | build |
promote | audit | rollback | init-env | drop-env | gc | status | diff-data` shell out to dbt-bigquery,
which talks to `Flip-to/bigquery-emulator` (`DBT_VIRTUAL_BQ_EMULATOR`, see `bq_emulator_project.py`).

The tests skip when no emulator is configured. CI sets `DBT_VIRTUAL_REQUIRE_BQ_EMULATOR=1` so that a
missing emulator or adapter fails the job instead of skipping.
"""

from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tests.bq_emulator_project import PROJECT, BqProject, emulator_unavailable_reason

_REASON = emulator_unavailable_reason()
if _REASON and os.environ.get("DBT_VIRTUAL_REQUIRE_BQ_EMULATOR") == "1":
    raise RuntimeError(f"DBT_VIRTUAL_REQUIRE_BQ_EMULATOR=1 but: {_REASON}")
pytestmark = pytest.mark.skipif(_REASON is not None, reason=_REASON or "")

ORDERS = (
    "{{ config(materialized='table', partition_by={'field': 'order_date', 'data_type': 'date'},"
    " cluster_by=['id']) }}\n"
    "select 1 as id, date '2026-01-01' as order_date, 10 as amount\n"
    "union all select 2, date '2026-01-02', 20\n"
)
EVENTS_V1 = (
    "{{ config(materialized='incremental', unique_key='event_id',"
    " partition_by={'field': 'event_date', 'data_type': 'date'}) }}\n"
    "select 1 as event_id, date '2026-01-01' as event_date, 'a' as kind\n"
    "union all select 2, date '2026-01-02', 'b'\n"
    "{% if is_incremental() %} union all select 3, date '2026-01-03', 'c' {% endif %}\n"
)
# v2 changes the transformation (new fingerprint): `kind` is upper-cased.
EVENTS_V2 = EVENTS_V1.replace("'a' as kind", "'A' as kind").replace("'b'", "'B'").replace("'c'", "'C'")
VIEW = "{{ config(materialized='view') }}\nselect id, amount * 2 as dbl from {{ ref('orders') }}\n"
UDF = "{{ config(materialized='virtual_function', parameters='n INT64', returns='INT64') }}\nn * 2\n"
TVF = (
    "{{ config(materialized='table_function', parameters='min_id INT64') }}\n"
    "select id, amount from {{ ref('orders') }} where id >= min_id\n"
)
MODELS = {
    "orders": ORDERS,
    "events": EVENTS_V1,
    "orders_v": VIEW,
    "udf_double": UDF,
    "tvf_orders": TVF,
}


@pytest.fixture
def proj(tmp_path: Path):
    p = BqProject(tmp_path, dict(MODELS))
    try:
        yield p
    finally:
        p.drop_everything()



def _fq(p: BqProject, dataset: str, name: str) -> str:
    return f"`{p.client.project}.{dataset}.{name}`"


def test_full_lifecycle_on_real_dbt_bigquery(proj: BqProject, capfd: pytest.CaptureFixture) -> None:
    from google.api_core.exceptions import NotFound

    prod, stg, phys = proj.schemas["prod"], proj.schemas["staging"], proj.physical

    # plan + build release r1 in staging, then promote to prod.
    assert proj.cli("plan", "--env", "staging") == 0
    fp1 = json.loads((proj.dir / ".dbt_virtual" / "fingerprints.json").read_text("utf-8"))["by_name"]
    assert proj.cli("build", "--env", "staging", "--release", "r1") == 0
    assert (f"orders__{fp1['orders']}", "TABLE") in proj.tables(phys)
    assert proj.query(f"select id, dbl from {_fq(proj, stg, 'orders_v')} order by id") == [(1, 20), (2, 40)]
    assert proj.query(f"select {_fq(proj, stg, 'udf_double')}(21)") == [(42,)]
    assert proj.query(f"select id from {_fq(proj, stg, 'tvf_orders')}(2)") == [(2,)]

    assert proj.cli("promote", "--from", "staging", "--to", "prod", "--release", "r1") == 0
    assert proj.query(f"select id, dbl from {_fq(proj, prod, 'orders_v')} order by id") == [(1, 20), (2, 40)]
    assert proj.query(f"select count(*) from {_fq(proj, prod, 'orders')}") == [(2,)]
    assert proj.query(f"select {_fq(proj, prod, 'udf_double')}(5)") == [(10,)]
    assert proj.query(f"select id from {_fq(proj, prod, 'tvf_orders')}(1) order by id") == [(1,), (2,)]

    # A row only the clone can carry: a v2 build that seeds from prod's v1 table keeps it.
    fp_events_v1 = fp1["events"]
    proj.query(
        f"insert into {_fq(proj, phys, 'events__' + fp_events_v1)} values (99, date '2026-01-09', 'seeded')"
    )

    # Release r2 changes `events` only: `orders` is REUSE, `events` is seeded by CLONE from prod.
    # A row that only an in-place rebuild of `orders` (create or replace) would remove: with the
    # state of the warehouse, `orders` is REUSE and is not rebuilt.
    orders_v1 = _fq(proj, phys, "orders__" + fp1["orders"])
    proj.query(f"insert into {orders_v1} values (77, date '2026-01-07', 700)")
    state = str(proj.dir / "state.json")
    assert proj.cli("status", "--env", "staging", "--output", state) == 0

    proj.write_models({"events": EVENTS_V2})
    assert proj.cli("plan", "--env", "staging") == 0
    fp2 = json.loads((proj.dir / ".dbt_virtual" / "fingerprints.json").read_text("utf-8"))["by_name"]
    assert fp2["events"] != fp1["events"] and fp2["orders"] == fp1["orders"]
    assert proj.cli("build", "--env", "staging", "--release", "r2", "--state-file", state) == 0
    assert proj.query(f"select count(*) from {orders_v1} where id = 77") == [(1,)]
    seeded = proj.query(
        f"select event_id, kind from {_fq(proj, phys, 'events__' + fp2['events'])} order by event_id"
    )
    assert seeded == [(1, "A"), (2, "B"), (3, "C"), (99, "seeded")]

    assert proj.cli("audit", "--from", "staging", "--to", "prod", "--release", "r2") == 0
    assert proj.cli("promote", "--from", "staging", "--to", "prod", "--release", "r2") == 0
    assert proj.query(f"select count(*) from {_fq(proj, prod, 'events')}") == [(4,)]

    # Instant rollback to r1: prod's `events` view points at the v1 table again.
    assert proj.cli("rollback", "--env", "prod") == 0
    assert proj.query(f"select count(*) from {_fq(proj, prod, 'events')}") == [(3,)]
    assert proj.query(f"select kind from {_fq(proj, prod, 'events')} where event_id = 1") == [("a",)]

    # Ephemeral environment: zero-compute views over prod's tables, then drop.
    pr1 = proj.schemas["pr_1"]
    assert proj.cli("init-env", "--env", "pr_1", "--from", "prod") == 0
    assert proj.query(f"select count(*) from {_fq(proj, pr1, 'orders')}") == [(3,)]  # incl. row 77
    assert proj.cli("drop-env", "--env", "pr_1") == 0
    with pytest.raises(NotFound):
        proj.tables(pr1)

    # Janitor, status and the row-level data diff.
    assert proj.cli("gc", "--dry-run") == 0
    assert proj.cli("status", "--env", "staging", "--output", str(proj.dir / "state2.json")) == 0
    state_after = json.loads((proj.dir / "state2.json").read_text("utf-8"))
    assert "events" in json.dumps(state_after)
    capfd.readouterr()
    assert proj.cli("diff-data", "--from", "staging", "--to", "prod", "--format", "json") == 0
    out = capfd.readouterr().out
    summary = json.loads(out[out.index("{") :])
    by_model = {m["model"]: m for m in summary["models"]}
    # Staging holds r2 (`events` upper-cased, plus row 99), prod serves r1 again after the rollback.
    assert by_model["events"]["status"] == "differs", by_model["events"]
    assert by_model["events"]["only_candidate"] + by_model["events"]["changed"] > 0
    assert by_model["orders"]["status"] == "identical", by_model["orders"]


def test_build_select_never_rebuilds_a_reuse_table(proj: BqProject) -> None:
    """`build --select` narrows the plan: a REUSE table that the selector matches is not rebuilt."""
    phys = proj.physical
    assert proj.cli("plan", "--env", "staging") == 0
    fp1 = json.loads((proj.dir / ".dbt_virtual" / "fingerprints.json").read_text("utf-8"))["by_name"]
    assert proj.cli("build", "--env", "staging", "--release", "r1") == 0

    # A row that only an in-place rebuild of `orders` (create or replace) would remove.
    orders_v1 = _fq(proj, phys, "orders__" + fp1["orders"])
    proj.query(f"insert into {orders_v1} values (77, date '2026-01-07', 700)")

    state = str(proj.dir / "state.json")
    assert proj.cli("status", "--env", "staging", "--output", state) == 0
    proj.write_models({"events": EVENTS_V2})
    args = ["build", "--env", "staging", "--release", "r2", "--state-file", state]
    assert proj.cli(*args, "--select", "orders events") == 0
    assert proj.query(f"select count(*) from {orders_v1} where id = 77") == [(1,)]
    fp2_events = json.loads((proj.dir / ".dbt_virtual" / "fingerprints.json").read_text("utf-8"))[
        "by_name"
    ]["events"]
    # Nothing is promoted yet, so there is no base table to seed from: `events` is built in full
    # (2 rows; the third only appears on an incremental run).
    assert proj.query(f"select count(*) from {_fq(proj, phys, 'events__' + fp2_events)}") == [(2,)]


def test_fingerprints_do_not_depend_on_dbt_empty(tmp_path: Path) -> None:
    """`DBT_EMPTY=true` wraps `source()` / `ref()` at compile time; the CLI must not hash that."""
    p = BqProject(
        tmp_path,
        {
            "raw_summary": "{{ config(materialized='table') }}\nselect count(*) as n from {{ source('raw', 'raw_events') }}\n",
            "derived": "{{ config(materialized='table') }}\nselect n + 1 as n from {{ ref('raw_summary') }}\n",
        },
    )
    try:
        assert p.cli("plan", "--env", "staging") == 0
        full = json.loads((p.dir / ".dbt_virtual" / "fingerprints.json").read_text("utf-8"))["by_name"]
        assert p.cli("plan", "--env", "staging", env={"DBT_EMPTY": "true"}) == 0
        empty = json.loads((p.dir / ".dbt_virtual" / "fingerprints.json").read_text("utf-8"))["by_name"]
        assert empty == full
    finally:
        p.drop_everything()


MULTI_MODELS = {
    "orders": "{{ config(materialized='table', schema='gold') }}\n"
    "select 1 as id, 10 as amount union all select 2, 25\n",
    "daily": "{{ config(materialized='table') }}\nselect 7 as d\n",
    "big_total": "{{ config(materialized='virtual_function', schema='spacetime', parameters='min_amount INT64',"
    " returns='INT64') }}\n(select sum(amount) from {{ ref('orders') }} where amount >= min_amount)\n",
    "gold_rows": "{{ config(materialized='table_function', schema='spacetime', parameters='min_id INT64') }}\n"
    "select id from {{ ref('orders') }} where id >= min_id\n",
}


def test_incremental_fingerprint_follows_a_dispatched_macro_of_the_incremental_branch(tmp_path: Path) -> None:
    events = EVENTS_V1.replace("{% if is_incremental() %}", "{% if is_incremental() %} {{ keep() }}")
    p = BqProject(tmp_path, {"events": events})
    macro = p.dir / "macros" / "keep.sql"
    macro.parent.mkdir(exist_ok=True)
    text = (
        "{% macro keep() %}{{ adapter.dispatch(macro_name='keep')() }}{% endmacro %}\n"
        "{% macro bigquery__keep() %} where event_id > 1 {% endmacro %}\n"
    )
    try:
        macro.write_text(text, encoding="utf-8")
        before = p.fingerprints()["events"]
        macro.write_text(text.replace("> 1", "> 2"), encoding="utf-8")
        assert p.fingerprints()["events"] != before
    finally:
        p.drop_everything()


def test_multi_dataset_environments_refresh_and_demotion_on_bigquery(tmp_path: Path) -> None:
    """Prod spreads objects over datasets by custom schema (`gold`, `spacetime`); staging uses one.

    Covers promotion of tables, a scalar UDF and a TVF into their own datasets, `dbt-virtual run`
    (refresh in place), rollback by the recorded schema of each object and demotion of an object
    removed from the project.
    """
    p = BqProject(
        tmp_path,
        MULTI_MODELS,
        prod_datasets={"default": "prod", "gold": "prod_gold", "spacetime": "prod_spacetime"},
    )
    try:
        prod = f"p{p.tag}_prod"
        gold = f"p{p.tag}_prod_gold"
        space = f"p{p.tag}_prod_spacetime"
        assert p.cli("build", "--env", "staging", "--release", "r1") == 0
        assert p.cli("promote", "--from", "staging", "--to", "prod", "--release", "r1") == 0

        assert [n for n, _ in p.tables(prod)] == ["daily"]
        assert [n for n, _ in p.tables(gold)] == ["orders"]
        assert p.query(f"select {_fq(p, space, 'big_total')}(20)") == [(25,)]
        assert p.query(f"select id from {_fq(p, space, 'gold_rows')}(2)") == [(2,)]
        keys = dict(
            p.query(
                f"select model_name, schema_key from `{PROJECT}.{p.physical}._environments` "
                "where environment = 'prod'"
            )
        )
        assert keys == {"orders": "gold", "daily": None, "big_total": "spacetime", "gold_rows": "spacetime"}

        # `dbt-virtual run` refreshes the unchanged tables of prod in place.
        assert p.cli("run", "--env", "prod", "--select", "daily") == 0
        assert p.query(f"select d from `{PROJECT}.{prod}.daily`") == [(7,)]

        # r2 changes `daily`; rollback restores r1 by the recorded schema of each object.
        p.write_models({"daily": "{{ config(materialized='table') }}\nselect 8 as d\n"})
        assert p.cli("build", "--env", "staging", "--release", "r2") == 0
        assert p.cli("promote", "--from", "staging", "--to", "prod", "--release", "r2") == 0
        assert p.query(f"select d from `{PROJECT}.{prod}.daily`") == [(8,)]
        assert p.cli("rollback", "--env", "prod") == 0
        assert p.query(f"select d from `{PROJECT}.{prod}.daily`") == [(7,)]

        # A routine removed from the project is demoted (dropped from prod) by the next promote.
        (p.dir / "models" / "gold_rows.sql").unlink()
        assert p.cli("build", "--env", "staging", "--release", "r3") == 0
        assert p.cli("promote", "--from", "staging", "--to", "prod", "--release", "r3") == 0
        assert p.query(f"select {_fq(p, space, 'big_total')}(20)") == [(25,)]
        with pytest.raises(Exception, match="(?i)not found|gold_rows"):
            p.query(f"select id from {_fq(p, space, 'gold_rows')}(2)")
    finally:
        p.drop_everything()


def _table_kind(p: BqProject, dataset: str, ident: str) -> tuple:
    rows = p.query(
        f"select table_type, base_table_name from `{PROJECT}`.`{dataset}`.INFORMATION_SCHEMA.TABLES"
        f" where table_name = '{ident}'"
    )
    assert len(rows) == 1, (dataset, ident, rows)
    return rows[0]


def test_adopt_clones_legacy_tables_through_the_real_clone_script(proj: BqProject) -> None:
    """`dbt-virtual adopt` on BigQuery (regression of the adopt split on `;`, Flip-to/dbt-virtual#36).

    On BigQuery `clone_table_sql` is a `BEGIN ... EXCEPTION ... END` script. adopt used to cut it at
    every `;` and real BigQuery refused the pieces (`Syntax error: Expected ";" but got end of
    script`). The emulator runs the script as BigQuery does, so this test fails if adopt splits it
    again. `events` is a legacy table already 3 clones deep: adopt copies it instead of failing.
    """
    prod, phys = proj.schemas["prod"], proj.physical
    # The legacy deployment, written by hand in prod's dataset (not by dbt-virtual).
    proj.query(f"create table `{PROJECT}.{prod}.orders` as select 1 as id, 10 as amount union all select 2, 20")
    proj.query(f"create table `{PROJECT}.{proj.raw}.e0` as select 1 as event_id union all select 2")
    proj.query(f"create table `{PROJECT}.{proj.raw}.e1` clone `{PROJECT}.{proj.raw}.e0`")
    proj.query(f"create table `{PROJECT}.{proj.raw}.e2` clone `{PROJECT}.{proj.raw}.e1`")
    proj.query(f"create table `{PROJECT}.{prod}.events` clone `{PROJECT}.{proj.raw}.e2`")
    assert _table_kind(proj, prod, "events") == ("CLONE", "e2")

    fp = proj.fingerprints("prod")
    assert proj.cli("adopt", "--env", "prod", "--release", "adopt1", "--skip-compile") == 0

    # orders: cloned (depth 1). events: 3 clones deep, so the 4th link is a copy.
    assert _table_kind(proj, phys, f"orders__{fp['orders']}")[0] == "CLONE"
    assert _table_kind(proj, phys, f"events__{fp['events']}") == ("BASE TABLE", None)
    assert proj.query(f"select count(*) from `{PROJECT}.{phys}.events__{fp['events']}`") == [(2,)]
    # prod now serves views over the physical tables; the legacy tables are gone.
    assert dict(proj.tables(prod))["orders"] == "VIEW"
    assert dict(proj.tables(prod))["events"] == "VIEW"
    assert proj.query(f"select id, amount from `{PROJECT}.{prod}.orders` order by id") == [(1, 10), (2, 20)]
    assert proj.query(f"select count(*) from `{PROJECT}.{prod}.events`") == [(2,)]
    pointers = dict(
        proj.query(
            f"select model_name, physical_identifier from `{PROJECT}.{phys}._environments`"
            " where environment = 'prod' and model_name in ('orders', 'events')"
        )
    )
    assert pointers["orders"].endswith(f"orders__{fp['orders']}"), pointers
    assert pointers["events"].endswith(f"events__{fp['events']}"), pointers


def test_drop_env_frees_the_tables_of_its_releases_once_they_are_old_enough(tmp_path: Path) -> None:
    """Built with two dbt threads and `--release`, dropped, then collected; a fresh table is kept."""
    model = (
        "{{ config(materialized='table') }}\nselect n from (select %d as n, date '2026-01-01' as day)\n"
        "where day >= date '{{ var('start_date', '2000-01-01') }}'\n"
    )
    p = BqProject(tmp_path, {"one": model % 1, "two": model % 2}, extra_targets=("pr_a",), threads=2)
    config = p.dir / "dbt_project.yml"
    config.write_text(
        config.read_text("utf-8").replace("    env_schemas:\n", "    partial_build_vars: [start_date]\n    env_schemas:\n"),
        encoding="utf-8",
    )
    try:
        assert p.cli("build", "--env", "pr_a", "--release", "pr1-sha") == 0
        tables = p.tables(p.physical)
        assert len([t for t, _ in tables if t.startswith(("one__", "two__"))]) == 2
        assert p.cli("drop-env", "--env", "pr_a") == 0
        releases = _fq(p, p.physical, "_releases")
        assert p.query(f"select distinct status from {releases}") == [("expired",)]

        # Reopened: one row per model again, none of them expired.
        assert p.cli("build", "--env", "pr_a", "--release", "pr1-sha") == 0
        assert p.query(f"select model_name, status from {releases} order by 1") == [
            ("one", "candidate"), ("two", "candidate")
        ]  # fmt: skip
        assert p.cli("drop-env", "--env", "pr_a") == 0

        # Nothing refers to the tables any more, but they are younger than `--retention-days`.
        assert p.cli("gc", "--retention-days", "1", "--retention-releases", "1") == 0
        assert p.tables(p.physical) == tables
        assert p.cli("gc", "--retention-days", "0", "--retention-releases", "1") == 0
        assert not [t for t, _ in p.tables(p.physical) if t.startswith(("one__", "two__"))]

        # Plain dbt with fingerprints from the CLI, over a date window: the tables are `partial`.
        window = json.dumps({"start_date": "2026-06-01"})
        assert p.cli("dbt", "--env", "pr_a", "build", "--target", "pr_a", "--vars", window) == 0
        built = [t for t, _ in p.tables(p.physical) if t.startswith(("one__", "two__"))]
        assert len(built) == 2 and p.query(f"select count(*) from {_fq(p, p.physical, built[0])}") == [(0,)]
        pointers = _fq(p, p.physical, "_environments")
        assert p.query(f"select distinct environment, build_quality from {pointers}") == [("pr_a", "partial")]
    finally:
        p.drop_everything()


def test_pull_requests_with_the_same_window_share_tables_that_stay_partial(
    tmp_path: Path, capfd: pytest.CaptureFixture
) -> None:
    model = (
        "{{ config(materialized='table') }}\nselect n from (select 1 as n, date '2026-01-01' as day)\n"
        "where day >= date '{{ var('start_date', '2000-01-01') }}'\n"
    )
    p = BqProject(tmp_path, {"one": model}, extra_targets=("pr_a", "pr_b", "pr_c"))
    config = p.dir / "dbt_project.yml"
    config.write_text(
        config.read_text("utf-8").replace("    env_schemas:\n", "    partial_build_vars: [start_date]\n    env_schemas:\n"),
        encoding="utf-8",
    )
    state = str(p.dir / "state.json")

    def build(env: str, start: str) -> None:
        args = ["build", "--env", env, "--release", f"r_{env}", "--vars", f"{{start_date: {start}}}"]
        if p.tables(p.physical):  # the emulator has no INFORMATION_SCHEMA in an empty dataset
            assert p.cli("status", "--env", env, "--output", state) == 0
            args += ["--state-file", state]
        assert p.cli(*args) == 0

    try:
        build("pr_a", "2025-06-01")
        (table,) = [t for t, _ in p.tables(p.physical) if t.startswith("one__")]
        p.query(f"insert into {_fq(p, p.physical, table)} (n) values (99)")  # gone once dbt rebuilds the table

        build("pr_b", "2025-06-01")
        assert sorted(p.query(f"select n from {_fq(p, p.schemas['pr_b'], 'one')}")) == [(1,), (99,)]
        for registry in ("_environments", "_releases"):
            rows = p.query(f"select distinct build_quality from {_fq(p, p.physical, registry)}")
            assert rows == [("partial",)], registry
        promote = ("promote", "--from", "pr_b", "--to", "prod", "--release", "r_pr_b", "--skip-fingerprint-check")
        capfd.readouterr()
        assert p.cli(*promote) != 0
        out = capfd.readouterr()
        assert "built partially" in out.out + out.err
        assert p.tables(p.schemas["prod"]) == []

        build("pr_c", "2025-07-01")
        assert p.query(f"select n from {_fq(p, p.schemas['pr_c'], 'one')}") == [(1,)]
    finally:
        p.drop_everything()


def test_a_persistent_staging_as_base_environment(tmp_path: Path, capfd: pytest.CaptureFixture) -> None:
    """`base_environment: staging`: PR environments start from staging, prod keeps its guards, and the CLI
    defaults follow the base."""
    dated = "{{ config(materialized='table') }}\nselect 1 as id, '{{ var('label', 'none') }}' as label\n"
    p = BqProject(tmp_path, {"dated": dated}, base_environment="staging")
    label = ("--vars", json.dumps({"label": "ci"}))
    try:
        assert p.cli("build", "--env", "staging", "--release", "r1", "--vars", json.dumps({"label": "old"})) == 0
        assert p.cli("promote", "--from", "staging", "--to", "prod", "--release", "r1", "--skip-fingerprint-check") == 0
        assert "dbt-virtual audit" in capfd.readouterr().out  # on by default: prod is listed
        assert p.cli("build", "--env", "staging", "--release", "r2", *label) == 0  # staging is ahead of prod

        # init-env and status without --from / --base-env read staging.
        assert p.cli("init-env", "--env", "pr_1") == 0
        assert p.schemas["pr_1"].endswith("_staging_pr_1")
        assert p.query(f"select label from {_fq(p, p.schemas['pr_1'], 'dated')}") == [("ci",)]
        out = p.dir / "state.json"
        assert p.cli("status", "--env", "pr_1", "--output", str(out)) == 0
        state = json.loads(out.read_text("utf-8"))
        assert state["base_env_state"] and state["base_env_state"] == state["env_state"]

        # init-env would promote staging into prod with no audit, lock or seal check.
        capfd.readouterr()
        assert p.cli("init-env", "--env", "prod") != 0
        assert "Refusing to repoint 'prod'" in capfd.readouterr().out

        # The refresh takes the vars of the build; without them the fingerprint differs and it refuses.
        assert p.cli("run", "--env", "staging", *label) == 0
        assert p.cli("run", "--env", "staging") == 2

        assert p.cli("drop-env", "--env", "prod", "--target", "staging") != 0
        assert p.query(f"select label from {_fq(p, p.schemas['prod'], 'dated')}") == [("old",)]
        assert p.cli("drop-env", "--env", "pr_1", "--target", "staging") == 0
    finally:
        p.drop_everything()


def test_defer_with_state_selectors_and_a_parent_another_environment_built(tmp_path: Path) -> None:
    """A CI selection (`state:modified` with `--defer`) builds the same whether or not another environment
    has already built the unselected parent."""
    up = "{{ config(materialized='table') }}\nselect 1 as a\n"
    down = "{{ config(materialized='table') }}\nselect a from {{ ref('up') }}\n"
    p = BqProject(tmp_path, {"up": up, "down": down}, extra_targets=("pr_a", "pr_b", "pr_c"))
    try:
        # Production runs without the package; its manifest is the comparison state.
        p.dbt("run", "--target", "prod", "--target-path", "prodstate",
              "--vars", json.dumps({"dbt_virtual": {"enabled": False}}))  # fmt: skip
        p.query(f"update {_fq(p, p.schemas['prod'], 'up')} set a = 100 where true")
        ci = ["--select", "state:modified.body", "--exclude", "up",
              "--defer", "--state", str(p.dir / "prodstate")]  # fmt: skip

        p.write_models({"down": down.replace("select a ", "select a + 1 as a ")})
        assert p.cli("build", "--env", "pr_a", *ci) == 0
        assert p.query(f"select a from {_fq(p, p.schemas['pr_a'], 'down')}") == [(101,)]  # deferred to prod

        assert p.cli("build", "--env", "pr_b", "--select", "up") == 0  # now the shared table exists
        p.write_models({"down": down.replace("select a ", "select a + 2 as a ")})
        assert p.cli("build", "--env", "pr_a", *ci) == 0
        assert p.query(f"select a from {_fq(p, p.schemas['pr_a'], 'down')}") == [(3,)]
        assert [t for t, _ in p.tables(p.schemas["pr_a"])] == ["down"]

        # A model that lists its parent's columns while compiling, through the passthrough; `--vars` in YAML.
        # BigQuery returns no columns for a missing parent, so the model itself fails when dbt did not defer.
        body = (
            "{{ config(materialized='table') }}\n"
            "{% set cols = adapter.get_columns_in_relation(ref('up')) | map(attribute='name') | list %}\n"
            "{% if execute and not cols %}{{ exceptions.raise_compiler_error('no columns') }}{% endif %}\n"
            "select {{ cols | join(', ') }} from {{ ref('up') }}\n"
        )
        p.write_models({"down": body + "where {{ var('keep', true) }} and date '{{ var('day', none) }}' is not null\n"})
        before = {t for t, _ in p.tables(p.physical)}
        only_down = ["--select", "down", "--defer", "--state", str(p.dir / "prodstate"), "--vars", "{keep: false, day: 2026-01-01}"]
        assert p.cli("dbt", "--env", "pr_c", "build", "--target", "pr_c", *only_down) == 0
        assert p.cli("build", "--env", "pr_c", *only_down) == 0
        new = {t for t, _ in p.tables(p.physical)} - before
        assert len([t for t in new if t.startswith("down__")]) == 1, new  # both computed the same fingerprint
        assert p.query(f"select count(a) from {_fq(p, p.schemas['pr_c'], 'down')}") == [(0,)]
    finally:
        p.drop_everything()


def test_two_overlapping_builds_never_drop_each_others_table(tmp_path: Path) -> None:
    """`pr_b` builds the same new incremental while `pr_a` is still running a later model. Before the build
    leases, `pr_b` took the unregistered table for a leftover, dropped it and both builds exited 0."""
    # Runs until a row appears in the table named by `wait`, or until the time `until`.
    waits = (
        "{{ config(materialized='table') }}\n"
        "{% if execute and var('wait', none) %}{% set ns = namespace(done=false) %}"
        "{% for i in range(100000) %}{% if not ns.done %}"
        "{% set n = run_query('select count(*) from `' ~ var('wait') ~ '`').rows[0][0] %}"
        "{% set ns.done = n > 0 or modules.datetime.datetime.now().timestamp() > (var('until') | float) %}"
        "{% endif %}{% endfor %}{% endif %}select id from {{ ref('inc') }}\n"
    )
    inc = "{{ config(materialized='incremental', unique_key='id') }}\nselect 1 as id\n"
    p = BqProject(tmp_path, {"inc": inc, "waits": waits}, extra_targets=("pr_a", "pr_b"))
    try:
        gate = f"{PROJECT}.{p.raw}.release_pr_a"
        p.query(f"create table `{gate}` (id int64)")
        fps = p.fingerprints("pr_a")
        assert fps["inc"] == p.fingerprints("pr_b")["inc"]
        table = f"inc__{fps['inc']}"

        def build(env: str, *args: str, **extra):
            dbt_vars = json.dumps({"_dbt_virtual_fps": fps, "_dbt_virtual_env": env, **extra})
            return p.dbt(
                "build", "--target", env, "--target-path", f"t_{env}", "--vars", dbt_vars, *args, expect_ok=False
            )

        with ThreadPoolExecutor(1) as pool:
            first = pool.submit(build, "pr_a", wait=gate, until=time.time() + 300)
            try:
                while table not in dict(p.tables(p.physical)):
                    assert not first.done(), first.result().stdout
                    time.sleep(0.5)
                p.query(f"insert into `{PROJECT}.{p.physical}.{table}` (id) values (99)")  # marks pr_a's table
                second = build("pr_b", "--select", "inc")
                assert not first.done(), "pr_a finished before pr_b: the builds did not overlap"
                assert second.returncode != 0, second.stdout
                assert "another build is creating the same physical table" in second.stdout, second.stdout
                assert sorted(p.query(f"select id from `{PROJECT}.{p.physical}.{table}`")) == [(1,), (99,)]
            finally:
                p.query(f"insert into `{gate}` (id) values (1)")
            result = first.result()
        assert result.returncode == 0, result.stdout
        # pr_a is done, so the table is registered: the retry of pr_b uses it.
        retry = build("pr_b", "--select", "inc")
        assert retry.returncode == 0, retry.stdout
        assert "never registered" not in retry.stdout
        assert (99,) in p.query(f"select id from `{PROJECT}.{p.physical}.{table}`")
        assert p.query(f"select environment from `{PROJECT}.{p.physical}._locks`") == []
    finally:
        p.drop_everything()


def test_dates_in_vars_keep_a_windowed_build_out_of_prod(tmp_path: Path, capfd: pytest.CaptureFixture) -> None:
    """No `partial_build_vars`: the date in `--vars` alone marks what the build creates, views included."""
    events = (
        "{{ config(materialized='incremental', unique_key='id') }}\n"
        "select 1 as id, date '2026-01-09' as day\n"
    )
    recent = (
        "{{ config(materialized='view') }}\n"
        "select * from {{ ref('events') }} where day >= '{{ var('from_day', '2026-01-01') }}'\n"
    )
    p = BqProject(tmp_path, {"events": events, "recent": recent})
    window = ("--vars", json.dumps({"from_day": "2026-01-08"}))
    qualities = f"select model_name, build_quality from `{PROJECT}.{p.physical}._environments` where environment = "
    try:
        assert p.cli("build", "--env", "staging", "--release", "r1", *window) == 0
        assert sorted(p.query(qualities + "'staging'")) == [("events", "partial"), ("recent", "partial")]
        capfd.readouterr()
        assert p.cli("promote", "--from", "staging", "--to", "prod", "--release", "r1", "--skip-fingerprint-check") != 0
        assert "built partially" in capfd.readouterr().out

        # `events` reads no date var, so prod shares staging's partial table: prod stops until told to rebuild it.
        capfd.readouterr()
        assert p.cli("build", "--env", "prod") != 0
        assert "were built partially" in capfd.readouterr().out
        assert p.cli("build", "--env", "prod", "--full-refresh") == 0
        assert ("events", "full") in p.query(qualities + "'prod'")

        # A complete incremental table stays complete when a later run with a date only appends to it.
        assert p.cli("run", "--env", "prod", "--select", "events", *window) == 0
        assert ("events", "full") in p.query(qualities + "'prod'")

        # The table is gone: a run with a date creates a `partial` one, and the next loss is repaired in full.
        table = p.query(f"select physical_identifier from `{PROJECT}.{p.physical}._environments` where model_name = 'events'")[0][0]
        for args, quality in ((window, "partial"), ((), "full"), (("--start", "2026-01-08"), "partial"), ((), "full")):
            p.query(f"drop table `{PROJECT}.{table}`")
            assert p.cli("build", "--env", "prod", *args) == 0
            assert ("events", quality) in p.query(qualities + "'prod'")

        # A release built again without the window drops the row its view got from the partial build.
        for args in (("--start", "2026-01-08"), ()):
            assert p.cli("build", "--env", "staging", "--release", "r2", "--full-refresh", *args) == 0
        rows = p.query(f"select model_name, build_quality from `{PROJECT}.{p.physical}._releases` where release_id = 'r2'")
        assert sorted(rows) == [("events", "full"), ("recent", "full")]
    finally:
        p.drop_everything()


@pytest.mark.parametrize(
    ("extra", "refused"),
    [("", None), (", partition_expiration_days=30", "would drop days"), (", incremental_strategy='merge'", "does not replace whole days")],
)
def test_plan_checks_an_interval_declaration_of_a_partitioned_model(
    tmp_path: Path, capfd: pytest.CaptureFixture, extra: str, refused: str | None
) -> None:
    """The manifest dbt-bigquery writes for a declaration in a .yml file."""
    strategy = "" if "strategy" in extra else ", incremental_strategy='insert_overwrite'"
    p = BqProject(tmp_path, {
        "events": "{{ config(materialized='incremental', unique_key='day', partition_by={'field': 'day', 'data_type': 'date'}"
        f"{strategy}{extra}) }}}}\nselect date '2026-01-01' as day\n"
    })  # fmt: skip
    (p.dir / "models" / "events.yml").write_text(
        "version: 2\nmodels:\n  - name: events\n    config:\n      meta:\n        dbt_virtual:\n"
        "          interval: {column: day, start: 2026-01-01}\n", encoding="utf-8",
    )  # fmt: skip
    try:
        p.dbt("compile", "--target", "staging")
        if refused:
            with pytest.raises(SystemExit, match=refused):
                p.cli("plan", "--env", "staging", "--skip-compile")
        else:
            capfd.readouterr()
            assert p.cli("plan", "--env", "staging", "--skip-compile") == 0
            assert "fill=interval" in capfd.readouterr().out
    finally:
        p.drop_everything()


def test_an_interval_table_has_one_writer(tmp_path: Path, capfd: pytest.CaptureFixture) -> None:
    events = (
        "{{ config(materialized='incremental', incremental_strategy='insert_overwrite',\n"
        "    partition_by={'field': 'day', 'data_type': 'date'}, pre_hook=['{{ dbt_virtual.check_run_lease() }}'],\n"
        "    meta={'dbt_virtual': {'interval': {'column': 'day', 'start': '2026-01-01'}}}) }}\n"
        "select date '2026-01-09' as day, 1 as id\n"
    )
    p = BqProject(tmp_path, {"events": events})
    locks = f"`{PROJECT}.{p.physical}._locks`"
    leases = f"select owner from {locks} where environment like 'table:%'"
    promote = ("promote", "--from", "staging", "--to", "prod", "--release", "r1", "--skip-fingerprint-check")
    try:
        assert p.cli("build", "--env", "staging", "--release", "r1") == 0
        assert p.query(leases) == []
        table = p.query(
            f"select physical_identifier from `{PROJECT}.{p.physical}._environments` where environment = 'staging'"
        )[0][0].split(".")[-1].strip("`")
        p.query(
            f"insert into {locks} (environment, owner, acquired_at, expires_at) values ('table:{table}', "
            "'run:prod:other', current_timestamp(), timestamp_add(current_timestamp(), interval 1 hour))"
        )
        for args in (("build", "--env", "staging", "--full-refresh"), promote):
            capfd.readouterr()
            assert p.cli(*args) != 0
            assert "holds the same physical table" in capfd.readouterr().out
            assert p.query(leases) == [("run:prod:other",)]
        p.query(f"delete from {locks} where true")
        assert p.cli(*promote) == 0
        assert p.query(leases) == []

        # An earlier run of the same environment is taken over.
        p.query(
            f"insert into {locks} (environment, owner, acquired_at, expires_at) values ('table:{table}', "
            "'run:staging:cancelled', current_timestamp(), timestamp_add(current_timestamp(), interval 1 hour))"
        )
        assert p.cli("build", "--env", "staging", "--full-refresh") == 0
        assert p.query(leases) == []

        # A lease about to end is renewed.
        check = "pre_hook=['{{ dbt_virtual.check_run_lease() }}']"
        only = "where environment like \\'table:%\\'"
        age = f"update {locks} set expires_at = timestamp_add(current_timestamp(), interval 5 minute) {only}"
        seen = f"create or replace table `{PROJECT}.{p.physical}.seen` as select owner, expires_at > timestamp_add(current_timestamp(), interval 1 hour) as fresh from {locks} {only}"
        hooked = events.replace(check, f"pre_hook=['{age}', '{{{{ dbt_virtual.check_run_lease() }}}}', '{seen}']")
        p.write_models({"events": hooked})
        assert p.cli("build", "--env", "staging", "--full-refresh") == 0
        ((owner, fresh),) = p.query(f"select owner, fresh from `{PROJECT}.{p.physical}.seen`")
        assert owner.startswith("run:staging:") and fresh
        assert p.query(leases) == []

        # A run whose lease was taken does not write.
        steal = f"update {locks} set owner = \\'run:staging:newer\\' {only}"
        p.write_models({"events": events.replace(check, f"pre_hook=['{steal}', '{{{{ dbt_virtual.check_run_lease() }}}}']")})
        capfd.readouterr()
        assert p.cli("build", "--env", "staging", "--full-refresh") != 0
        assert "lost the lease" in capfd.readouterr().out
    finally:
        p.drop_everything()


def test_interval_days_are_recorded_and_inherited(tmp_path: Path) -> None:
    # Static partitions: the emulator does not run the script dbt writes for dynamic ones (`DECLARE`). `plan`
    # refuses a fixed list, so this test runs dbt directly, with fixed fingerprints: what is under test is the
    # record of days.
    events = (
        "{{ config(materialized='incremental', incremental_strategy='insert_overwrite',\n"
        "    partition_by={'field': 'day', 'data_type': 'date'}, partitions=[\"date '2026-01-09'\"],\n"
        "    pre_hook=['{{ dbt_virtual.check_run_lease() }}'],\n"
        "    meta={'dbt_virtual': {'interval': {'column': 'day', 'start': '2026-01-01'}}}) }}\n"
        "select date '2026-01-09' as day, 1 as id\n"
    )
    p = BqProject(tmp_path, {"events": events})
    yml = p.dir / "dbt_project.yml"
    yml.write_text(
        yml.read_text("utf-8").replace(
            "    base_environment:", "    interval_vars: {start: from_day, end: to_day}\n    base_environment:"
        ),
        encoding="utf-8",
    )

    def run(env: str, fingerprint: str, window: dict) -> None:
        dbt_vars = {"_dbt_virtual_env": env, "_dbt_virtual_fps": {"events": fingerprint}, **window}
        p.dbt("run", "--target", env, "--vars", json.dumps(dbt_vars))

    days = (
        f"select i.start_ts, i.end_ts, i.origin from `{PROJECT}.{p.physical}._intervals` as i "
        f"join `{PROJECT}.{p.physical}._environments` as e using (physical_identifier) "
        "where e.environment = '{env}' and i.origin != 'tracked' order by i.start_ts"
    )
    try:
        run("prod", "aaaaaaaaaaaa", {})
        ((start, today, origin),) = p.query(days.format(env="prod"))
        assert (start, origin) == ("2026-01-01", "built")
        run("staging", "bbbbbbbbbbbb", {"from_day": "2026-01-05", "to_day": "2026-01-07"})
        assert p.query(days.format(env="staging")) == [
            ("2026-01-01", "2026-01-05", "inherited"),
            ("2026-01-05", "2026-01-07", "built"),
            ("2026-01-07", today, "inherited"),
        ]
    finally:
        p.drop_everything()


def test_promote_fill_rebuilds_a_table_built_over_a_window(tmp_path: Path, capfd: pytest.CaptureFixture) -> None:
    # The `rebuild` half of `--fill`. The `interval` half needs dynamic `insert_overwrite`, which the emulator
    # does not run.
    p = BqProject(tmp_path, {"totals": "{{ config(materialized='table') }}\nselect 1 as id\n"})
    yml = p.dir / "dbt_project.yml"
    yml.write_text(
        yml.read_text("utf-8").replace(
            "    base_environment:", "    interval_vars: {start: from_day, end: to_day}\n    base_environment:"
        ),
        encoding="utf-8",
    )
    promote = ["promote", "--from", "staging", "--to", "prod", "--release", "r1", "--no-audit"]
    promote += ["--compile-target", "staging"]
    window = json.dumps({"from_day": "2026-01-01", "to_day": "2026-01-03"})
    try:
        assert p.cli("build", "--env", "staging", "--release", "r1", "--vars", window) == 0
        capfd.readouterr()
        assert p.cli(*promote) != 0
        assert p.cli(*promote, "--fill", "--dry-run") == 0
        assert "rebuild whole: totals" in capfd.readouterr().out

        assert p.cli(*promote, "--fill") == 0
        assert p.query(f"select id from `{PROJECT}.{p.schemas['prod']}.totals`") == [(1,)]
    finally:
        p.drop_everything()


def test_only_production_writes_the_interval_table_it_uses(tmp_path: Path) -> None:
    # Static partitions and fixed fingerprints, as in the record-of-days test above.
    events = (
        "{{ config(materialized='incremental', incremental_strategy='insert_overwrite',\n"
        "    partition_by={'field': 'day', 'data_type': 'date'}, partitions=[\"date '2026-01-09'\"],\n"
        "    pre_hook=['{{ dbt_virtual.check_run_lease() }}'],\n"
        "    meta={'dbt_virtual': {'interval': {'column': 'day', 'start': '2026-01-01'}}}) }}\n"
        "select date '2026-01-09' as day, 1 as id\n"
    )
    p = BqProject(tmp_path, {"events": events})
    yml = p.dir / "dbt_project.yml"
    yml.write_text(
        yml.read_text("utf-8").replace(
            "    base_environment:", "    interval_vars: {start: from_day, end: to_day}\n    base_environment:"
        ),
        encoding="utf-8",
    )

    def run(env: str, window: dict, expect_ok: bool = True):
        dbt_vars = {"_dbt_virtual_env": env, "_dbt_virtual_fps": {"events": "aaaaaaaaaaaa"}, **window}
        return p.dbt("run", "--target", env, "--vars", json.dumps(dbt_vars), expect_ok=expect_ok)

    try:
        run("prod", {})
        refused = run("staging", {"from_day": "2026-01-05", "to_day": "2026-01-07"}, expect_ok=False)
        assert refused.returncode != 0
        assert "only 'prod' writes the table it uses" in refused.stdout
    finally:
        p.drop_everything()


def test_two_windows_give_an_interval_model_one_fingerprint(tmp_path: Path) -> None:
    # Only `dbt compile` runs, so dynamic partitions are fine here.
    events = (
        "{{ config(materialized='incremental', incremental_strategy='insert_overwrite',\n"
        "    partition_by={'field': 'day', 'data_type': 'date'},\n"
        "    meta={'dbt_virtual': {'interval': {'column': 'day', 'start': '2026-01-01'}}}) }}\n"
        "select date '2026-01-09' as day\n"
        "where date '2026-01-09' >= date '{{ var('from_day', '2026-01-01') }}'\n"
    )
    p = BqProject(tmp_path, {"events": events})
    yml = p.dir / "dbt_project.yml"
    yml.write_text(
        yml.read_text("utf-8").replace(
            "    base_environment:",
            "    fingerprint_without_interval_vars: true\n"
            "    interval_vars: {start: from_day, end: to_day}\n    base_environment:",
        ),
        encoding="utf-8",
    )

    def fingerprint(first: str, last: str) -> str:
        window = json.dumps({"from_day": first, "to_day": last})
        assert p.cli("plan", "--env", "staging", "--vars", window) == 0
        data = json.loads((p.dir / ".dbt_virtual" / "fingerprints.json").read_text("utf-8"))
        return data["by_name"]["events"]

    try:
        assert fingerprint("2026-01-01", "2026-01-03") == fingerprint("2026-01-05", "2026-01-09")
    finally:
        p.drop_everything()
