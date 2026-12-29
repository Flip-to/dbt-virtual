"""Real dbt-duckdb: a build with dates in `--vars` registers what it creates as `partial`.

DECISION(dates_in_vars_make_new_objects_partial). The package cannot know which vars are windows, so before this a
table built over a window, without `partial_build_vars`, could be promoted to production.
"""

from __future__ import annotations

import json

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


def test_new_objects_of_a_build_over_dates_are_partial_and_refused_by_promote(make_project) -> None:  # noqa: F811
    proj = make_project({"days": SOURCE, "events": EVENTS, "totals": TOTALS, "recent": RECENT})
    _build(proj, "staging", "r1", WINDOW)

    assert _quality(proj, "staging") == {"events": "partial", "totals": "partial", "recent": "partial"}
    refused = proj.operation(
        "virtual_promote", {"from_env": "staging", "to_env": "prod", "release_id": "r1"}, expect_ok=False
    )
    assert refused.returncode != 0
    assert "built partially" in refused.stdout
    assert proj.relations("analytics") == []


def test_a_run_over_dates_leaves_a_complete_incremental_full(make_project) -> None:  # noqa: F811
    """The scheduled refresh: it adds days to a table that PR environments clone from."""
    proj = make_project({"days": SOURCE, "events": EVENTS, "totals": TOTALS, "recent": RECENT})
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
    proj.dbt(
        "build", "--target", "prod", "--full-refresh", "--select", "events",
        "--vars", json.dumps({"_dbt_virtual_fps": _fingerprints(proj, "prod", WINDOW), "_dbt_virtual_env": "prod", **WINDOW}),
    )  # fmt: skip
    assert _quality(proj, "prod")["events"] == "partial"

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


def test_the_cli_deploys_a_partial_view_again_without_a_window(make_project) -> None:  # noqa: F811
    over_totals = "{{ config(materialized='view') }}\nselect n, '{{ var('from_day', '') }}' as w from {{ ref('totals') }}\n"
    proj = make_project({"days": SOURCE, "totals": TOTALS, "recent": over_totals})
    window = ("--vars", json.dumps(WINDOW))
    proj.dbt("build", "--target", "staging", "--select", "days")  # not virtual: the CLI does not build it
    assert proj.cli("build", "--env", "staging", *window) == 0
    assert proj.cli("build", "--env", "staging") == 0
    assert _quality(proj, "staging") == {"totals": "full", "recent": "full"}
