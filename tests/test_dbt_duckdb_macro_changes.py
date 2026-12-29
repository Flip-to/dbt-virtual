"""Real dbt-duckdb: a macro used only by an incremental branch is part of the model's fingerprint.

`dbt compile` renders `is_incremental()` as False for a table that does not exist yet, so the macro's SQL is not
in the compiled SQL, and the raw SQL only holds the call.
"""

from __future__ import annotations

from test_dbt_duckdb_regressions import make_project  # noqa: F401 - fixture

MACRO = "{% macro keep_filter() %} where id > {threshold} {% endmacro %}\n"
EVENTS = """{{ config(materialized='incremental') }}
select * from (values (1), (2), (3)) as t(id)
{% if is_incremental() %} {{ keep_filter() }} {% endif %}
"""
PLAIN = "{{ config(materialized='table') }}\nselect 1 as id\n"


def test_incremental_fingerprint_follows_macros_of_the_incremental_branch(make_project) -> None:  # noqa: F811
    proj = make_project({"events": EVENTS, "plain": PLAIN})
    macro = proj.dir / "macros" / "keep_filter.sql"
    macro.write_text(MACRO.replace("{threshold}", "1"), encoding="utf-8")
    before = proj.fingerprints("staging")
    macro.write_text(MACRO.replace("{threshold}", "2"), encoding="utf-8")
    after = proj.fingerprints("staging")

    assert after["events"] != before["events"]
    assert after["plain"] == before["plain"]
