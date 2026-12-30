"""Real dbt-duckdb: a build with dates in `--vars` registers what it creates as `partial`.

DECISION(dates_in_vars_make_new_objects_partial). The package cannot know which vars are windows, so before this a
table built over a window, without `partial_build_vars`, could be promoted to production.
"""

from __future__ import annotations

import json

import duckdb
import pytest
from test_dbt_duckdb_regressions import PROJECT_YML, make_project  # noqa: F401 - fixture

DAYS = "select range as day from range(date '2026-01-01', date '2026-01-11', interval 1 day)"
# A non-virtual view reads the window, so the dates never reach a virtual model's fingerprint.
SOURCE = (
    "{{ config(materialized='view', virtual_env=false) }}\n"
    f"select * from ({DAYS}) where day >= '{{{{ var('from_day', '2026-01-01') }}}}'\n"
)
EVENTS = "{{ config(materialized='incremental', unique_key='day') }}\nselect * from {{ ref('days') }}\n"
TOTALS = "{{ config(materialized='table') }}\nselect count(*) as n from {{ ref('days') }}\n"
RECENT = (
    "{{ config(materialized='view') }}\n"
    "select * from {{ ref('events') }} where day >= '{{ var('from_day', '2026-01-01') }}'\n"
)
WINDOW = {"from_day": "2026-01-08"}


def _fingerprints(proj, env: str, extra: dict) -> dict[str, str]:
    """As `dbt-virtual build` computes them: compiled with the same vars."""
    proj.dbt("compile", "--target", env, "--vars", json.dumps(extra))
    assert proj.cli("plan", "--env", env, "--skip-compile") == 0
    return json.loads((proj.dir / ".dbt_virtual" / "fingerprints.json").read_text("utf-8"))["by_name"]


def _run_build(proj, env: str, release: str, extra: dict, *args: str, expect_ok: bool = True):
    dbt_vars = {
        "_dbt_virtual_fps": _fingerprints(proj, env, extra),
        "_dbt_virtual_env": env,
        "_dbt_virtual_release": release,
        **extra,
    }
    return proj.dbt("build", "--target", env, "--vars", json.dumps(dbt_vars), *args, expect_ok=expect_ok)


def _build(proj, env: str, release: str, extra: dict) -> None:
    _run_build(proj, env, release, extra)
    if release:
        proj.operation("virtual_seal_release", {"release_id": release}, env=env)


def _quality(proj, env: str) -> dict[str, str]:
    return dict(
        proj.query(
            "SELECT model_name, build_quality FROM analytics_physical._environments "
            f"WHERE environment = '{env}'"
        )
    )


def _write(proj, *statements: str) -> None:
    con = duckdb.connect(proj.db_path)
    for sql in statements:
        con.execute(sql)
    con.close()


@pytest.fixture(params=["batch", "per_model"])
def make_project_in_mode(request, make_project):  # noqa: F811
    def _make(models: dict[str, str]):
        proj = make_project(models)
        (proj.dir / "dbt_project.yml").write_text(
            PROJECT_YML.replace("    use_ctas", f"    registry_write_mode: {request.param}\n    use_ctas"), encoding="utf-8"
        )
        return proj

    return _make


def test_new_objects_of_a_build_over_dates_are_partial_and_refused_by_promote(make_project_in_mode) -> None:
    proj = make_project_in_mode({"days": SOURCE, "events": EVENTS, "totals": TOTALS, "recent": RECENT})
    _build(proj, "staging", "r1", WINDOW)

    assert _quality(proj, "staging") == {"events": "partial", "totals": "partial", "recent": "partial"}
    refused = proj.operation(
        "virtual_promote", {"from_env": "staging", "to_env": "prod", "release_id": "r1"}, expect_ok=False
    )
    assert refused.returncode != 0
    assert "built partially" in refused.stdout
    assert proj.relations("analytics") == []


def test_a_run_over_dates_leaves_a_complete_incremental_full(make_project_in_mode) -> None:
    """The scheduled refresh: it adds days to a table that PR environments clone from."""
    proj = make_project_in_mode({"days": SOURCE, "events": EVENTS, "totals": TOTALS, "recent": RECENT})
    _build(proj, "prod", "", {})
    assert _quality(proj, "prod") == {"events": "full", "totals": "full", "recent": "full"}

    _build(proj, "prod", "", WINDOW)
    # The table is rebuilt over the window and the view is another view: both are new, the incremental is not.
    assert _quality(proj, "prod") == {"events": "full", "totals": "partial", "recent": "partial"}

    _build(proj, "prod", "", {})
    assert _quality(proj, "prod") == {"events": "full", "totals": "full", "recent": "full"}


def test_full_refresh_over_dates_and_listed_vars(make_project) -> None:  # noqa: F811
    proj = make_project({"days": SOURCE, "events": EVENTS, "totals": TOTALS, "recent": RECENT})
    _build(proj, "prod", "", {})
    _build(proj, "staging", "", {})  # the same tables
    proj.dbt(
        "build", "--target", "prod", "--full-refresh", "--select", "events",
        "--vars", json.dumps({"_dbt_virtual_fps": _fingerprints(proj, "prod", WINDOW), "_dbt_virtual_env": "prod", **WINDOW}),
    )  # fmt: skip
    assert _quality(proj, "prod")["events"] == "partial"

    # Staging points at the same table, so its pointer says so too.
    assert _quality(proj, "staging")["events"] == "partial"
    # An older package version left that pointer `full`: a release completed from it must still not be.
    _write(proj, "UPDATE analytics_physical._environments SET build_quality = 'full' WHERE environment = 'staging'")
    proj.operation("virtual_snapshot_release", {
        "env": "staging", "release_id": "r1",
        "models_json": json.dumps({"events": {"materialized": "incremental"}, "totals": {"materialized": "table"}}),
    })  # fmt: skip
    in_release = proj.query("SELECT model_name, build_quality FROM analytics_physical._releases WHERE release_id = 'r1'")
    assert dict(in_release) == {"events": "partial", "totals": "full"}

    (proj.dir / "dbt_project.yml").write_text(
        PROJECT_YML.replace("    use_ctas_for_clone: true\n", "    use_ctas_for_clone: true\n    complete_build_vars: [from_day]\n"),
        encoding="utf-8",
    )
    # `events` is the table prod full-refreshed over the window above. A listed var is no window.
    proj.dbt("compile", "--target", "staging")
    refused = _run_build(proj, "staging", "r2", WINDOW, expect_ok=False)
    assert "were built partially" in refused.stdout


def test_a_run_without_a_window_stops_at_a_partial_table_until_full_refresh(make_project) -> None:  # noqa: F811
    proj = make_project({"days": SOURCE, "events": EVENTS, "totals": TOTALS, "recent": RECENT})
    _build(proj, "staging", "", WINDOW)
    table = f"analytics_physical.events__{_fingerprints(proj, 'staging', {})['events']}"
    # A second push over a window adds to the table: the days it never loaded stay missing.
    _build(proj, "staging", "", WINDOW)
    assert _quality(proj, "staging")["events"] == "partial"
    before = proj.query(f"select count(*) from {table}")

    refused = _run_build(proj, "staging", "", {}, expect_ok=False)
    assert "Nothing was dropped or added" in refused.stdout
    assert proj.query(f"select count(*) from {table}") == before

    _run_build(proj, "staging", "", {}, "--full-refresh")
    assert _quality(proj, "staging") == {"events": "full", "totals": "full", "recent": "full"}
    assert proj.query(f"select count(*) from {table}") > before


GATE = " where (select case when max(stop) = 1 then error('stop now') else true end from analytics.gate)"


def test_a_partial_table_that_is_gone_is_built_again_in_full(make_project) -> None:  # noqa: F811
    """Also after a try that failed, and for a model that never full-refreshes."""
    kept = EVENTS.replace("unique_key='day'", "unique_key='day', full_refresh=false")
    proj = make_project({"days": SOURCE, "events": EVENTS.rstrip() + GATE, "kept": kept})
    _write(proj, "CREATE TABLE analytics.gate AS SELECT 0 AS stop")
    _build(proj, "staging", "", WINDOW)
    assert _quality(proj, "staging") == {"events": "partial", "kept": "partial"}
    fps = _fingerprints(proj, "staging", {})
    tables = [f"analytics_physical.{name}__{fps[name]}" for name in ("events", "kept")]
    _write(proj, *(f"DROP TABLE {table}" for table in tables), "UPDATE analytics.gate SET stop = 1")

    _run_build(proj, "staging", "", {}, expect_ok=False)
    assert _quality(proj, "staging") == {"events": "partial", "kept": "full"}
    assert proj.query("SELECT * FROM analytics_physical._locks") == []

    _write(proj, "UPDATE analytics.gate SET stop = 0")
    _build(proj, "staging", "", {})
    assert _quality(proj, "staging") == {"events": "full", "kept": "full"}
    assert [proj.query(f"select count(*) from {table}") for table in tables] == [[(10,)], [(10,)]]


def test_a_complete_table_that_is_gone_is_partial_when_dates_create_it_again(make_project) -> None:  # noqa: F811
    proj = make_project({"days": SOURCE, "events": EVENTS})
    _build(proj, "prod", "", {})
    _write(proj, f"DROP TABLE analytics_physical.events__{_fingerprints(proj, 'prod', {})['events']}")
    _build(proj, "prod", "", WINDOW)
    assert _quality(proj, "prod") == {"events": "partial"}


def test_a_full_refresh_over_dates_marks_a_table_that_is_gone(make_project) -> None:  # noqa: F811
    """`full_refresh: false` makes the model append, also with `--full-refresh`."""
    proj = make_project({"days": SOURCE, "events": EVENTS.replace("unique_key='day'", "unique_key='day', full_refresh=false")})
    _build(proj, "prod", "", {})
    _write(proj, f"DROP TABLE analytics_physical.events__{_fingerprints(proj, 'prod', {})['events']}")
    _run_build(proj, "prod", "", WINDOW, "--full-refresh")
    assert _quality(proj, "prod") == {"events": "partial"}


def test_a_sample_is_partial(make_project) -> None:  # noqa: F811
    days = "{{ config(materialized='view', virtual_env=false, event_time='day') }}\n" + DAYS + "\n"
    proj = make_project({"days": days, "totals": TOTALS})
    _run_build(proj, "staging", "", {}, "--sample", "{'start': '2026-01-03', 'end': '2026-01-06'}")
    assert proj.query("select n from analytics_staging.totals") == [(3,)]
    assert _quality(proj, "staging") == {"totals": "partial"}


def test_a_table_cloned_again_over_dates_is_partial(make_project) -> None:  # noqa: F811
    """The base table is an older version: the days between it and the window are missing."""
    proj = make_project({"days": SOURCE, "events": EVENTS})
    _build(proj, "prod", "", {})
    proj.write_models({"days": SOURCE, "events": EVENTS.replace("select *", "select day, 1 as v")})
    _build(proj, "staging", "", {})
    assert _quality(proj, "staging") == {"events": "full"}
    _write(proj, f"DROP TABLE analytics_physical.events__{_fingerprints(proj, 'staging', {})['events']}")
    _build(proj, "staging", "", WINDOW)
    assert _quality(proj, "staging") == {"events": "partial"}


MICROBATCH = (
    "{{ config(materialized='incremental', incremental_strategy='microbatch', event_time='day', begin='2026-01-01',"
    " batch_size='day') }}\n"
    "select * from {{ ref('days') }}"
)
EVENT_TIMES = ("--event-time-start", "2026-01-03", "--event-time-end", "2026-01-06")


@pytest.mark.parametrize("existed", [False, True], ids=["new-table", "gone-table"])
def test_a_microbatch_window_is_partial_also_after_a_retry(make_project, existed: bool) -> None:  # noqa: F811
    days = "{{ config(materialized='view', virtual_env=false, event_time='day') }}\n" + DAYS + "\n"
    # One batch fails while `stop` is 1.
    gate = " where (select case when max(stop) = 1 and max(day) = date '2026-01-04' then error('stop now') else true end from analytics.gate, {{ ref('days') }})"
    proj = make_project({"days": days, "events": MICROBATCH + gate + "\n"})
    _write(proj, "CREATE TABLE analytics.gate AS SELECT 0 AS stop")
    if existed:
        _build(proj, "staging", "", {})
        assert _quality(proj, "staging") == {"events": "full"}
        _write(proj, f"DROP TABLE analytics_physical.events__{_fingerprints(proj, 'staging', {})['events']}")
    _write(proj, "UPDATE analytics.gate SET stop = 1")
    _run_build(proj, "staging", "", {}, *EVENT_TIMES, expect_ok=False)
    assert _quality(proj, "staging") == ({"events": "partial"} if existed else {})
    _write(proj, "UPDATE analytics.gate SET stop = 0")
    proj.dbt("retry", "--target", "staging")
    table = f"analytics_physical.events__{_fingerprints(proj, 'staging', {})['events']}"
    assert proj.query(f"select count(*) from {table}") == [(3,)]
    assert _quality(proj, "staging") == {"events": "partial"}


def test_the_cli_deploys_a_partial_view_and_function_again_without_a_window(make_project) -> None:  # noqa: F811
    """Neither reads the date, so without the quality the plan would reuse both."""
    proj = make_project({
        "days": SOURCE,
        "totals": TOTALS,
        "recent": "{{ config(materialized='view') }}\nselect n from {{ ref('totals') }}\n",
        "plus_one": "{{ config(materialized='virtual_function', parameters='x') }}\n(x + 1)\n",
    })  # fmt: skip
    state = proj.dir / "state.json"
    proj.dbt("build", "--target", "staging", "--select", "days")  # not virtual: the CLI does not build it
    assert proj.cli("build", "--env", "staging", "--vars", json.dumps(WINDOW)) == 0
    assert _quality(proj, "staging") == {"totals": "partial", "recent": "partial", "plus_one": "partial"}
    assert proj.cli("status", "--env", "staging", "--output", str(state)) == 0
    assert proj.cli("build", "--env", "staging", "--state-file", str(state)) == 0
    assert _quality(proj, "staging") == {"totals": "full", "recent": "full", "plus_one": "full"}


def test_the_cli_start_is_a_window_for_what_a_build_creates(make_project) -> None:  # noqa: F811
    """No date in `--vars`, and `--end` alone counts too."""
    proj = make_project({"events": EVENTS.replace("{{ ref('days') }}", f"({DAYS})"), "totals": TOTALS.replace("{{ ref('days') }}", f"({DAYS})")})
    assert proj.cli("build", "--env", "staging", "--release", "r1", "--select", "events", "--start", "2026-01-08") == 0
    assert proj.cli("build", "--env", "staging", "--release", "r1", "--select", "totals", "--end", "2026-01-10") == 0
    assert _quality(proj, "staging") == {"events": "partial", "totals": "partial"}
    refused = proj.operation(
        "virtual_promote", {"from_env": "staging", "to_env": "prod", "release_id": "r1"}, expect_ok=False
    )
    assert "built partially" in refused.stdout
    assert proj.relations("analytics") == []


def test_run_with_a_start_keeps_a_complete_incremental_and_marks_one_that_is_gone(make_project) -> None:  # noqa: F811
    """A failed run over a gone table must leave `partial` behind, so the mark is written before the model runs."""
    proj = make_project({"events": EVENTS.replace("{{ ref('days') }}", f"({DAYS})").rstrip() + GATE + "\n"})
    _write(proj, "CREATE SCHEMA IF NOT EXISTS analytics", "CREATE TABLE analytics.gate AS SELECT 0 AS stop")
    assert proj.cli("build", "--env", "prod") == 0
    assert proj.cli("run", "--env", "prod", "--start", "2026-01-08") == 0
    assert _quality(proj, "prod") == {"events": "full"}

    table = proj.query("SELECT physical_identifier FROM analytics_physical._environments")[0][0]
    _write(proj, f"DROP TABLE {table}", "UPDATE analytics.gate SET stop = 1")
    assert proj.cli("run", "--env", "prod", "--start", "2026-01-08") != 0
    assert _quality(proj, "prod") == {"events": "partial"}


def test_a_view_cut_by_the_cli_start_is_partial_although_prod_holds_it_complete(make_project) -> None:  # noqa: F811
    """The CLI compiles without `--start`, so both views have the same fingerprint."""
    recent = (
        "{{ config(materialized='view') }}\n"
        f"select * from ({DAYS}) where day >= '{{{{ var('_dbt_virtual_start', '2026-01-01') }}}}'\n"
    )
    proj = make_project({"recent": recent})
    assert proj.cli("build", "--env", "prod") == 0
    assert proj.cli("build", "--env", "staging", "--release", "r1", "--start", "2026-01-08") == 0
    assert proj.query("SELECT count(DISTINCT fingerprint) FROM analytics_physical._environments") == [(1,)]
    assert proj.query("SELECT count(*) FROM analytics_staging.recent") == [(3,)]
    assert _quality(proj, "staging") == {"recent": "partial"}
    refused = proj.operation(
        "virtual_promote", {"from_env": "staging", "to_env": "prod", "release_id": "r1"}, expect_ok=False
    )
    assert "built partially" in refused.stdout
    assert proj.query("SELECT count(*) FROM analytics.recent") == [(10,)]


def test_a_cut_view_or_table_does_not_reach_prod_through_a_complete_release(make_project) -> None:  # noqa: F811
    """The view's DDL is stored under the same fingerprint, and `run` rebuilds a release's table without a release."""
    start = "'{{ var('_dbt_virtual_start', '2026-01-01') }}'"
    proj = make_project({
        "recent": f"{{{{ config(materialized='view') }}}}\nselect * from ({DAYS}) where day >= {start}\n",
        "totals": f"{{{{ config(materialized='table') }}}}\nselect * from ({DAYS}) where day >= {start}\n",
    })  # fmt: skip
    state = proj.dir / "state.json"
    promote = {"from_env": "staging", "to_env": "prod"}
    assert proj.cli("build", "--env", "staging", "--release", "r1") == 0
    assert proj.cli("build", "--env", "pr_7", "--target", "staging", "--release", "p1", "--select", "recent", "--start", "2026-01-08") == 0
    assert proj.cli("status", "--env", "staging", "--output", str(state)) == 0
    assert proj.cli("build", "--env", "staging", "--release", "r2", "--state-file", str(state)) == 0
    proj.operation("virtual_promote", {**promote, "release_id": "r2"})
    assert proj.query("SELECT count(*) FROM analytics.recent") == [(10,)]
    proj.operation("virtual_init_env", {"env": "pr_8", "from_env": "prod"})
    assert proj.query("SELECT count(*) FROM analytics_pr_8.recent") == [(10,)]

    assert proj.cli("run", "--env", "staging", "--select", "totals", "--start", "2026-01-08") == 0
    refused = proj.operation("virtual_promote", {**promote, "release_id": "r1"}, expect_ok=False)
    assert "built partially" in refused.stdout and "totals" in refused.stdout


def test_a_release_built_again_without_the_window_can_be_promoted(make_project) -> None:  # noqa: F811
    """A view adds a release row per build: the partial one must not stay next to the complete one."""
    recent = f"{{{{ config(materialized='view') }}}}\nselect * from ({DAYS}) where day >= '{{{{ var('_dbt_virtual_start', '2026-01-01') }}}}'\n"
    proj = make_project({"recent": recent})
    assert proj.cli("build", "--env", "staging", "--release", "r1", "--start", "2026-01-08") == 0
    assert proj.cli("build", "--env", "staging", "--release", "r1") == 0
    assert proj.query("SELECT build_quality FROM analytics_physical._releases") == [("full",)]
    proj.operation("virtual_promote", {"from_env": "staging", "to_env": "prod", "release_id": "r1"})
    assert proj.query("SELECT count(*) FROM analytics.recent") == [(10,)]


def test_promote_deploys_a_view_again_that_was_cut_in_prod(make_project) -> None:  # noqa: F811
    """Same fingerprint and place: skipping it as unchanged left the cut view, marked complete."""
    recent = f"{{{{ config(materialized='view') }}}}\nselect * from ({DAYS}) where day >= '{{{{ var('_dbt_virtual_start', '2026-01-01') }}}}'\n"
    proj = make_project({"recent": recent})
    assert proj.cli("build", "--env", "staging", "--release", "r1") == 0
    assert proj.cli("build", "--env", "prod", "--start", "2026-01-08") == 0
    assert (proj.query("SELECT count(*) FROM analytics.recent"), _quality(proj, "prod")) == ([(3,)], {"recent": "partial"})
    proj.operation("virtual_promote", {"from_env": "staging", "to_env": "prod", "release_id": "r1"})
    assert (proj.query("SELECT count(*) FROM analytics.recent"), _quality(proj, "prod")) == ([(10,)], {"recent": "full"})


def test_the_partial_mark_of_a_rebuilt_table_outlives_the_pointer_that_wrote_it(make_project_in_mode) -> None:
    proj = make_project_in_mode({"totals": f"{{{{ config(materialized='table') }}}}\nselect * from ({DAYS})\n"})
    promote = {"from_env": "staging", "to_env": "prod", "release_id": "r1"}
    assert proj.cli("build", "--env", "staging", "--release", "r1") == 0
    assert proj.cli("run", "--env", "staging", "--start", "2026-01-08") == 0
    # What a build of new code (the pointer moves on) or `drop-env` leaves behind.
    _write(proj, "DELETE FROM analytics_physical._environments")
    refused = proj.operation("virtual_promote", promote, expect_ok=False)
    assert "built partially" in refused.stdout and "totals" in refused.stdout

    assert proj.cli("build", "--env", "staging", "--full-refresh") == 0  # complete again, outside the release
    for _ in range(2):  # the pointer of the first promotion is now the latest registration
        proj.operation("virtual_promote", promote)
        assert _quality(proj, "prod") == {"totals": "full"}


def test_a_release_is_complete_and_sealed_in_both_registry_modes(make_project_in_mode) -> None:
    proj = make_project_in_mode({name: f"{{{{ config(materialized='table') }}}}\nselect '{name}' as v\n" for name in ("a", "b")})
    assert proj.cli("build", "--env", "staging") == 0
    assert proj.cli("build", "--env", "staging", "--release", "r1", "--select", "a") == 0
    rows = proj.query("SELECT model_name, sealed_at IS NOT NULL FROM analytics_physical._releases WHERE release_id = 'r1' ORDER BY 1")
    assert rows == [("a", True), ("b", True)]  # `b` was not built by the release
    proj.operation("virtual_promote", {"from_env": "staging", "to_env": "prod", "release_id": "r1"})
    assert proj.query("SELECT v FROM analytics.b") == [("b",)]


def test_a_release_built_again_holds_one_version_and_a_failed_rebuild_unseals_it(make_project_in_mode) -> None:
    model = "{{{{ config(materialized='table') }}}}\nselect '{0}' as v\n"
    view = "{{{{ config(materialized='view') }}}}\nselect {0} as v\n"
    proj = make_project_in_mode({"a": model.format("a1"), "b": model.format("b"), "v": view.format(1)})
    assert proj.cli("build", "--env", "staging", "--release", "r1") == 0
    proj.operation("virtual_init_env", {"env": "pr_1", "from_env": "staging"})
    proj.write_models({"a": model.format("a2"), "v": view.format(2)})
    assert proj.cli("build", "--env", "staging", "--release", "r1") == 0
    versions = proj.query("SELECT model_name, count(DISTINCT fingerprint) FROM analytics_physical._releases WHERE release_id = 'r1' GROUP BY 1 ORDER BY 1")
    assert versions == [("a", 1), ("b", 1), ("v", 1)]
    # `pr_1` still has the first version of the view: a release of it finds the DDL.
    proj.operation("virtual_snapshot_release", {"env": "pr_1", "release_id": "p1", "models_json": json.dumps({"v": {"materialized": "view"}})})
    ddl = proj.query("SELECT routine_ddl_template FROM analytics_physical._releases WHERE release_id = 'p1'")
    assert len(ddl) == 1 and "select 1 as v" in ddl[0][0]

    (proj.dir / "tests").mkdir(exist_ok=True)
    (proj.dir / "tests" / "a_is_empty.sql").write_text("select * from {{ ref('a') }}", encoding="utf-8")
    proj.write_models({"a": model.format("a3"), "b": model.format("b")})
    assert proj.cli("build", "--env", "staging", "--release", "r1") != 0
    refused = proj.operation("virtual_promote", {"from_env": "staging", "to_env": "prod", "release_id": "r1"}, expect_ok=False)
    assert "release r1 is not sealed" in refused.stdout

    # A build that does not run `a` again seals no release with the version that failed.
    state = proj.dir / "state.json"
    assert proj.cli("status", "--env", "staging", "--output", str(state)) == 0
    assert proj.cli("build", "--env", "staging", "--release", "r1", "--select", "b") != 0
    assert proj.cli("build", "--env", "staging", "--release", "r2", "--state-file", str(state)) != 0
    _write(proj, "UPDATE analytics_physical._releases SET sealed_at = now() WHERE release_id = 'r2'")  # sealed before `a` failed
    assert proj.cli("build", "--env", "staging", "--release", "r2", "--state-file", str(state)) != 0
    sealed = "SELECT DISTINCT release_id FROM analytics_physical._releases WHERE sealed_at IS NOT NULL AND release_id IN ('r1', 'r2')"
    assert proj.query(sealed) == []

    # The code goes back to the version that passed. It is reused, so the newest row of `a` is the failed one.
    (proj.dir / "tests" / "a_is_empty.sql").unlink()
    proj.write_models({"a": model.format("a2"), "b": model.format("b")})
    assert proj.cli("status", "--env", "staging", "--output", str(state)) == 0
    assert proj.cli("build", "--env", "staging", "--release", "r1", "--state-file", str(state)) == 0
    proj.operation("virtual_promote", {"from_env": "staging", "to_env": "prod", "release_id": "r1"})
    assert proj.query("SELECT v FROM analytics.a") == [("a2",)]


def test_a_promoted_release_keeps_its_versions(make_project_in_mode) -> None:
    model = "{{{{ config(materialized='table') }}}}\nselect '{0}' as v\n"
    proj = make_project_in_mode({"a": model.format("a1"), "b": model.format("b")})
    assert proj.cli("build", "--env", "staging", "--release", "r1") == 0
    proj.operation("virtual_promote", {"from_env": "staging", "to_env": "prod", "release_id": "r1"})
    rows = "SELECT model_name, count(DISTINCT fingerprint) FROM analytics_physical._releases WHERE release_id = 'r1' GROUP BY 1 ORDER BY 1"
    tables = proj.relations("analytics_physical")

    proj.write_models({"a": model.format("a2")})
    assert proj.cli("build", "--env", "staging", "--release", "r1") != 0
    assert proj.relations("analytics_physical") == tables  # stopped before it built anything
    assert proj.query("SELECT v FROM analytics_staging.a") == [("a1",)]

    # The same code, or changed code that is not selected, gives the release no other version.
    assert proj.cli("build", "--env", "staging", "--release", "r1", "--select", "b") == 0
    assert proj.query(rows) == [("a", 1), ("b", 1)]

    assert proj.cli("build", "--env", "staging", "--release", "r2") == 0
    # `a` is reused now: the plan has nothing to build, and the release must not take it either.
    state = proj.dir / "state.json"
    assert proj.cli("status", "--env", "staging", "--output", str(state)) == 0
    assert proj.cli("build", "--env", "staging", "--release", "r1", "--state-file", str(state)) != 0
    assert proj.cli("build", "--env", "staging", "--release", "r1", "--select", "b", "--state-file", str(state)) == 0
    # By hand, without the check at the start: the version leaves the release at the end.
    by_hand = {"_dbt_virtual_fps": proj.fingerprints("staging"), "_dbt_virtual_env": "staging", "_dbt_virtual_release": "r1"}
    late = proj.dbt("build", "--target", "staging", "--vars", json.dumps(by_hand), expect_ok=False)
    bare = proj.dbt("build", "--target", "staging", "--vars", json.dumps({k: v for k, v in by_hand.items() if k != "_dbt_virtual_fps"}), expect_ok=False)
    assert bare.returncode != 0 and "release r1 is promoted, without the versions this run built of a, b" in bare.stdout
    assert late.returncode != 0 and "release r1 is promoted, without the versions this run built of a" in late.stdout
    assert proj.query(rows) == [("a", 1), ("b", 1)]
    # Nor an object that it does not have, built or only in the environment.
    proj.write_models({"c": model.format("c")})
    assert proj.cli("build", "--env", "staging", "--release", "r1", "--select", "c") != 0
    assert proj.cli("build", "--env", "staging", "--release", "r2") == 0
    assert proj.cli("build", "--env", "staging", "--release", "r1", "--select", "b") == 0
    assert proj.query(rows) == [("a", 1), ("b", 1)]
    proj.operation("virtual_promote", {"from_env": "staging", "to_env": "prod", "release_id": "r2"})
    assert proj.query("SELECT v FROM analytics.a") == [("a2",)]
    assert proj.cli("rollback", "--env", "prod", "--to-release", "r1") == 0
    assert "c" not in proj.relations("analytics")
    assert proj.query("SELECT v FROM analytics.a") == [("a1",)]
    assert proj.query(rows) == [("a", 1), ("b", 1)]


def test_gc_finds_the_table_of_a_version_its_release_no_longer_has(make_project_in_mode) -> None:
    model = "{{{{ config(materialized='table') }}}}\nselect '{0}' as v\n"
    proj = make_project_in_mode({"a": model.format("a1")})
    assert proj.cli("build", "--env", "staging", "--release", "r1") == 0
    proj.write_models({"a": model.format("a2")})
    assert proj.cli("build", "--env", "staging", "--release", "r1") == 0

    def tables() -> list[str]:
        return [v for (t,) in proj.query("SELECT table_name FROM information_schema.tables WHERE table_name LIKE 'a\\_\\_%' ESCAPE '\\'")
                for (v,) in proj.query(f"SELECT v FROM analytics_physical.{t}")]  # fmt: skip

    assert sorted(tables()) == ["a1", "a2"]
    assert proj.cli("gc", "--retention-days", "0") == 0
    assert tables() == ["a2"]


def test_what_failed_is_sealed_once_it_passes(make_project_in_mode) -> None:
    model = "{{{{ config(materialized='table') }}}}\nselect '{0}' as v\n"
    proj = make_project_in_mode({"a": model.format("a"), "b": model.format("b")})
    (proj.dir / "tests").mkdir(exist_ok=True)
    test = proj.dir / "tests" / "a_is_empty.sql"

    def sealed(release: str) -> bool:
        return proj.query(f"SELECT count(*) > 0 FROM analytics_physical._releases WHERE release_id = '{release}' AND sealed_at IS NOT NULL") == [(True,)]

    # `dbt retry` runs only the test.
    test.write_text("select * from {{ ref('a') }}", encoding="utf-8")
    assert proj.cli("build", "--env", "staging", "--release", "r1") != 0
    test.write_text("select * from {{ ref('a') }} where false", encoding="utf-8")
    proj.dbt("retry", "--target", "staging")
    assert sealed("r1")

    # A build of the same code.
    test.write_text("select * from {{ ref('a') }}", encoding="utf-8")
    assert proj.cli("build", "--env", "staging", "--release", "r2") != 0
    assert not sealed("r2")
    test.write_text("select * from {{ ref('a') }} where false", encoding="utf-8")
    assert proj.cli("build", "--env", "staging", "--release", "r2", "--select", "a") == 0
    assert sealed("r2")
    assert proj.query("SELECT count(*) FROM analytics_physical._releases WHERE status = 'failed'") == [(0,)]
