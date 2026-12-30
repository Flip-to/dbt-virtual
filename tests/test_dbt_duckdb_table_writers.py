"""Real dbt-duckdb: a tracked `interval` table that a persistent environment uses has one writer (spec, section 3)."""

from __future__ import annotations

import json

from tests.test_dbt_duckdb_record_days import CONFIG, DAYS, YML
from tests.test_dbt_duckdb_regressions import Project

FPS = {"events": "aaaaaaaaaaaa"}
# Ten days of data, each row saying which run wrote it. The fixed fingerprint makes every run use one table.
MODEL = (CONFIG % "") + DAYS.replace("as day from", "as day, '{{ var('who', 'x') }}' as who from")
ALL = ("2026-01-01", "2026-12-31")


def _run(p: Project, env: str, window: tuple[str, str] | None, *args: str, release: str = "", ok: bool = True) -> str:
    dbt_vars = {"_dbt_virtual_env": env, "_dbt_virtual_fps": FPS, "who": env}
    if window:
        dbt_vars["from_day"], dbt_vars["to_day"] = window
    if release:
        dbt_vars["_dbt_virtual_release"] = release
    return p.dbt("run", "--target", "staging", "--vars", json.dumps(dbt_vars), *args, expect_ok=ok).stdout


def _day(number: int) -> tuple[str, str]:
    return f"2026-01-{number:02}", f"2026-01-{number + 1:02}"


def _written_by(p: Project) -> dict[int, str]:
    return dict(p.query("select day(day), who from analytics_physical.events__aaaaaaaaaaaa"))


def _promote(p: Project, to_env: str) -> None:
    p.operation(
        "virtual_promote",
        {"from_env": "staging", "to_env": to_env, "release_id": "r1", "audit": False, "allow_unsealed": True},
        env="staging",
    )


def test_after_promotion_production_writes_the_table_and_the_others_reuse_it(tmp_path) -> None:
    p = Project(tmp_path, {"events": MODEL}, project_yml=YML)
    # A table that only PR environments use is filled by any of them.
    _run(p, "pr_1", _day(1))
    _run(p, "pr_2", _day(2))
    _run(p, "staging", ALL, release="r1")
    _promote(p, "prod")
    held = _written_by(p)
    assert held[4] == "staging"

    for env in ("pr_1", "staging"):
        assert "only 'prod' writes the table it uses" in _run(p, env, _day(4), ok=False)
    _promote(p, "shared_with_prod")
    assert "only 'prod' writes" in _run(p, "shared_with_prod", _day(4), ok=False)
    assert _written_by(p) == held

    _run(p, "prod", _day(4))
    assert _written_by(p) == {**held, 4: "prod"}
    # A window over `--full-refresh` would empty the other days, whoever asks.
    for env in ("prod", "pr_1"):
        assert "over a window would leave" in _run(p, env, _day(5), "--full-refresh", ok=False)
    assert _written_by(p) == {**held, 4: "prod"}
    _run(p, "prod", None, "--full-refresh")
    assert set(_written_by(p).values()) == {"prod"} and len(_written_by(p)) == 10


def test_interval_writers_changes_who_writes(tmp_path) -> None:
    yml = YML.replace("    interval_vars:", "    interval_writers: [staging, prod]\n    interval_vars:")
    p = Project(tmp_path, {"events": MODEL}, project_yml=yml)
    _run(p, "staging", ALL, release="r1")
    _promote(p, "prod")
    assert "only 'staging' writes" in _run(p, "prod", _day(4), ok=False)
    _run(p, "staging", _day(4))
    assert _written_by(p)[4] == "staging"
