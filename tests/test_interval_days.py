"""Macro tests of the record of days in `_intervals` (`macros/lifecycle/intervals.sql`), BigQuery SQL."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from tests.test_macros_execution import FakeRelation, MacroTestHarness

VARS = {"start": "from_day", "end": "to_day"}
UTC = "2026-01-20 00:00:00+00:00"


def _node(name: str, *parents: str, interval: bool = True, virtual: bool = True, lookback: int = 0) -> dict:
    meta = {"dbt_virtual": {"interval": {"column": "day", "start": "2026-01-01", "lookback": lookback}}} if interval else {}
    return {
        "unique_id": f"model.p.{name}",
        "name": name,
        "alias": f"{name}__fp",
        "database": "proj",
        "schema": "phys",
        "resource_type": "model",
        "config": {"materialized": "incremental" if interval else "table", "virtual_env": virtual, "meta": meta},
        "depends_on": {"nodes": [f"model.p.{p}" for p in parents]},
    }


class Registry:
    """A harness whose queries are answered from lists; DML is only recorded."""

    def __init__(self, *nodes: dict, adapter_type: str = "bigquery", **dbt_vars) -> None:
        package = {"physical_schema": "phys", "env_schemas": {"staging": "stg"}, "interval_vars": VARS}
        self.h = h = MacroTestHarness(
            vars_dict={"dbt_virtual": package, "_dbt_virtual_env": "staging",
                       "_dbt_virtual_fps": {n["name"]: "fp" for n in nodes}, **dbt_vars},
            target_name="staging", target_database="proj", adapter_type=adapter_type,
        )
        h.graph = {"nodes": {n["unique_id"]: n for n in nodes}}
        h.flags = SimpleNamespace(FULL_REFRESH=False, WHICH="run", EMPTY=False)
        h.context_extras = {
            "invocation_id": "run1",
            "run_started_at": datetime(2026, 1, 11, 5, tzinfo=timezone.utc),
            "selected_resources": [n["unique_id"] for n in nodes],
            "invocation_args_dict": {"vars": {k: v for k, v in dbt_vars.items() if not k.startswith("_")}},
        }
        h.macro_overrides = {"ensure_registry": lambda location=None: ""}
        self.days: list[tuple] = []  # physical_identifier, origin, start, end, recorded_at, created_at, run_id
        self.pointers = {n["name"]: "full" for n in nodes}
        self.created: dict[str, str] = {}
        self.tables: dict[str, str] = {}  # the table a pointer names, when not the current version's
        self.fps: dict[str, str] = {}
        self.first_day: str | None = "2026-01-01"
        self.last_day: str | None = "2026-01-11"
        h.query_executor = self._answer
        for n in nodes:
            h.existing_relations.add(("proj", "phys", n["alias"]))

    def _answer(self, sql: str):
        named = set(re.findall(r"'([^']+)'", sql))
        if re.match(r"\s*SELECT physical_identifier, origin", sql):
            rows = [(t, o, s, e, at, t.split(".")[1].split("__")[0], "fp", run, made)
                    for t, o, s, e, at, made, run in self.days if t in named]
            return rows, None
        if "__TABLES__" in sql:
            return [(t, c, UTC) for t, c in self.created.items() if t in named], None
        if re.match(r"\s*SELECT model_name, physical_identifier, build_quality", sql):
            return [(n, self.tables.get(n, f"phys.{n}__fp"), q, self.fps.get(n, "fp")) for n, q in self.pointers.items() if n in named], None
        if "AS last_day" in sql:
            tables = named & {n["alias"] for n in self.h.graph["nodes"].values()}
            return [(f"phys.{t}", self.last_day and self.first_day, self.last_day) for t in tables], None
        return [], None

    def track(self, name: str, *ranges: tuple[str, str], at: str = "t1", created: str | None = None) -> None:
        self.days.append((f"phys.{name}__fp", "tracked", "", "", "t0", None, None))
        for start, end in ranges:
            self.days.append((f"phys.{name}__fp", "built", f"2026-01-{start}", f"2026-01-{end}", at, created, None))

    def dml(self, verb: str) -> list[str]:
        return [q for q in self.h.executed_queries if q.startswith(verb)]

    def written(self) -> list[tuple[str, str, str, str]]:
        """(model, origin, start, end) of every inserted row."""
        rows = []
        for sql in self.dml("INSERT"):
            for line in sql.splitlines()[1:]:
                v = re.findall(r"'([^']*)'", line)
                rows.append((v[0], next(o for o in ("tracked", "built", "inherited", "pending") if o in v), v[3][-2:], v[4][-2:]))
        return rows

    def record(self, *names: str, status: str = "success") -> list[tuple[str, str, str]]:
        """on-run-end after a run over 2026-01-01..10 of `names`; returns the `built` rows."""
        nodes = [self.h.graph["nodes"][f"model.p.{n}"] for n in names]
        for n in names:
            self.days.append((f"phys.{n}__fp", "pending", "2026-01-01", "2026-01-11", "t9", None, "run1"))
        self.h.call_macro("this_run").setdefault("interval_models", []).extend(n["unique_id"] for n in nodes)
        self.h.call_macro("record_intervals", [SimpleNamespace(node=n, status=status) for n in nodes])
        return [(m, s, e) for m, origin, s, e in self.written() if origin == "built"]

    def read_parents(self, *names: str) -> None:
        nodes = [self.h.graph["nodes"][f"model.p.{n}"] for n in names]
        self.h.call_macro("this_run")["interval_parents"] = self.h.call_macro("parents_as_read", nodes)


@pytest.mark.parametrize("parents", [("far", "near"), ("near", "far")])
def test_a_parent_read_directly_counts_also_when_it_is_reached_through_another(parents) -> None:
    r = Registry(_node("far"), _node("near", "far"), _node("child", *parents))
    r.track("far", ("01", "04"))
    r.track("near", ("01", "11"))
    r.track("child")
    r.read_parents("far", "near")
    found = r.h.call_macro("virtual_ancestors", r.h.graph["nodes"]["model.p.child"])["virtual"]
    assert sorted(n["name"] for n in found) == ["far", "near"]
    assert r.record("child") == [("child", "01", "04")]


def test_only_a_model_below_no_foreign_model_records_days() -> None:
    r = Registry(_node("foreign", interval=False, virtual=False), _node("mid", "foreign"), _node("child", "mid"), _node("free"))
    records = {n["name"] for n in r.h.graph["nodes"].values() if r.h.call_macro("records_days", n)}
    assert records == {"free"}


@pytest.mark.parametrize(
    ("start", "end", "whole", "touched"),
    [
        ("2026-01-02", "2026-01-04", ("02", "04"), ("02", "04")),
        ("20260102", "20260104", ("02", "04"), ("02", "04")),
        ("2026-01-02 06:00:00", "2026-01-04 06:00", ("03", "04"), ("02", "05")),
        ("2026-01-02T00:00:00Z", "2026-01-04T00:00:00.000+00:00", ("02", "04"), ("02", "04")),
        # 2026-01-01 22:00 to 2026-01-03 22:00 UTC.
        ("2026-01-02T00:00:00+02:00", "2026-01-04 00:00:00 +0200", ("02", "03"), ("01", "04")),
        ("2026-01-02 21:00:00-03:00", "2026-01-04 21:00:00-03", ("03", "05"), ("03", "05")),
        # Inside one day.
        ("2026-01-02 06:00:00", "2026-01-02 07:00:00", ("03", "02"), ("02", "03")),
    ],
)
def test_a_window_with_times_covers_whole_days_and_touches_more(start, end, whole, touched) -> None:
    window = Registry(_node("events"), from_day=start, to_day=end).h.call_macro("interval_window")
    assert tuple(d[-2:] for d in window["whole"]) == whole
    assert tuple(d[-2:] for d in window["touched"]) == touched


def test_a_window_that_is_not_a_date_or_has_one_end_is_refused() -> None:
    with pytest.raises(RuntimeError, match="is not a date"):
        Registry(_node("events"), from_day="yesterday", to_day="2026-01-04").h.call_macro("interval_window")
    with pytest.raises(RuntimeError, match="set both"):
        Registry(_node("events"), from_day="2026-01-04").h.call_macro("interval_window")


def test_days_rewritten_in_part_are_removed_and_not_pending() -> None:
    r = Registry(_node("events"), from_day="2026-01-02 06:00:00", to_day="2026-01-04 06:00:00")
    r.track("events", ("01", "08"), created="1700")
    r.h.call_macro("prepare_intervals")
    assert r.written() == [
        ("events", "built", "01", "02"), ("events", "built", "05", "08"), ("events", "pending", "03", "04"),
    ]
    # What stays keeps when it was built and the table it was built in.
    kept = [line for line in r.dml("INSERT")[0].splitlines() if "'built'" in line]
    assert all("CAST('t1' AS TIMESTAMP)" in line and "'1700'" in line for line in kept)


def test_rows_that_stay_are_never_deleted_and_each_registry_gets_two_statements() -> None:
    r = Registry(_node("a"), _node("b"), _node("c"), from_day="2026-01-05", to_day="2026-01-07")
    for name in "abc":
        r.track(name, ("01", "03"), ("04", "09"))
    r.h.call_macro("prepare_intervals")
    (delete,) = r.dml("DELETE")
    assert "tracked" not in delete and "start_ts < '2026-01-07' AND end_ts > '2026-01-05'" in delete
    assert len(r.dml("INSERT")) == 1
    assert ("a", "built", "01", "03") not in r.written()
    assert not [row for row in r.written() if row[1] == "tracked"]
    assert len(r.dml("SELECT")) == 1  # no parents outside the run
    # A second hook of the same run finds it done.
    before = len(r.h.executed_queries)
    r.h.call_macro("prepare_intervals")
    assert len(r.h.executed_queries) == before


def test_a_killed_run_leaves_its_days_missing_and_the_next_one_clears_its_note() -> None:
    r = Registry(_node("events"), from_day="2026-01-05", to_day="2026-01-07")
    r.track("events", ("01", "03"))
    r.days.append(("phys.events__fp", "pending", "2026-01-03", "2026-01-05", "t2", None, "killed"))
    r.h.call_macro("prepare_intervals")
    assert "origin = 'pending'" in r.dml("DELETE")[0]
    assert r.written() == [("events", "pending", "05", "07")]


def test_many_rows_are_inserted_in_chunks() -> None:
    r = Registry(_node("events"))
    r.h.call_macro("write_interval_rows", "phys", "", ["(1)"] * 4001)
    assert [q.count("(1)") for q in r.dml("INSERT")] == [2000, 2000, 1]


def test_recording_takes_the_same_statements_for_any_number_of_models() -> None:
    def queries(count: int) -> int:
        names = [f"m{i}" for i in range(count)]
        r = Registry(*[_node(n, *names[:i][-1:]) for i, n in enumerate(names)])
        for n in names:
            r.track(n)
        assert r.record(*names) == [(n, "01", "11") for n in names]
        return len(r.h.executed_queries)

    assert queries(1) + 2 == queries(2) == queries(6)  # parents add a read of their pointers and one of their days


@pytest.mark.parametrize(
    "extra",
    [{"args": {"sample": "3 days"}}, {"args": {"event_time_start": "2026-01-02"}}, {"dbt_vars": {"other_day": "2026-01-03"}},
     {"dbt_vars": {"_dbt_virtual_start": "2026-01-03"}}, {"dbt_vars": {"_dbt_virtual_partial": True}}],
)
def test_a_run_cut_by_anything_but_the_window_records_nothing(extra) -> None:
    r = Registry(_node("events"), from_day="2026-01-05", to_day="2026-01-07", **extra.get("dbt_vars", {}))
    r.h.context_extras["invocation_args_dict"].update(extra.get("args", {}))
    r.track("events", ("01", "09"))
    r.h.call_macro("prepare_intervals")
    assert r.written() == [("events", "built", "01", "05"), ("events", "built", "07", "09")]


def test_a_model_that_sees_another_window_than_the_hook_is_not_written() -> None:
    # `vars: {my_project: {from_day: ...}}`: the package's hook does not see it, the model does.
    r = Registry(_node("events"))
    r.h.existing_relations.clear()
    r.h.call_macro("prepare_intervals")
    assert ("events", "pending", "01", "11") in r.written()
    r.h.vars_dict |= {"from_day": "2026-01-01", "to_day": "2026-01-04"}
    with pytest.raises(RuntimeError, match="top level of `vars:`"):
        r.h.call_macro("check_interval_window", r.h.graph["nodes"]["model.p.events"])
    assert not r.h.call_macro("this_run").get("interval_models")


def test_a_model_without_the_check_records_nothing() -> None:
    r = Registry(_node("events"))
    r.track("events")
    node = r.h.graph["nodes"]["model.p.events"]
    r.days.append(("phys.events__fp", "pending", "2026-01-01", "2026-01-11", "t9", None, "run1"))
    r.h.call_macro("record_intervals", [SimpleNamespace(node=node, status="success")])
    assert len(r.dml("DELETE")) == 1 and r.written() == []


def test_days_another_run_wrote_in_a_parent_during_this_run_do_not_count() -> None:
    r = Registry(_node("parent"), _node("child", "parent"))
    r.track("parent", ("01", "06"), at="t1")
    r.track("child")
    r.read_parents("parent")
    r.days = [d for d in r.days if not (d[0] == "phys.parent__fp" and d[1] == "built")]
    r.days += [("phys.parent__fp", "built", f"2026-01-{a}", f"2026-01-{b}", at, None, None)
               for a, b, at in (("01", "03", "t1"), ("03", "04", "t5"), ("04", "06", "t1"), ("06", "09", "t5"))]
    assert r.record("child") == [("child", "01", "03"), ("child", "04", "06")]


def test_days_of_a_parent_that_was_created_again_do_not_count() -> None:
    r = Registry(_node("parent"), _node("child", "parent"))
    r.track("parent", ("01", "06"), created="1700")
    r.track("child")
    r.read_parents("parent")
    r.created = {"parent__fp": "1800", "child__fp": "1900"}
    assert r.record("child") == []


def test_a_parent_whose_pointer_names_another_version_records_nothing() -> None:
    # With `--defer` or `ref_resolution: physical` the child can have read the compiled version instead.
    r = Registry(_node("parent"), _node("child", "parent"))
    r.track("parent", ("01", "06"))
    r.track("child")
    r.days += [("phys.parent__old", o, "2026-01-01", "2026-01-11", "t1", None, None) for o in ("tracked", "built")]
    r.tables["parent"] = "phys.parent__old"
    r.read_parents("parent")
    assert r.record("child") == []
    # Also when it moved to the compiled version during the run.
    r.tables.clear()
    assert r.record("child") == []


def test_a_view_of_another_version_records_nothing() -> None:
    view = _node("v", interval=False)
    view["config"]["materialized"] = "view"
    r = Registry(view, _node("child", "v"))
    r.track("child")
    r.fps["v"] = "old"
    r.read_parents("v")
    assert r.record("child") == []
    r.fps.clear()
    r.read_parents("v")
    assert r.record("child") == [("child", "01", "11")]


def test_a_table_built_from_a_default_window_is_not_complete() -> None:
    dim = _node("dim", interval=False) | {"raw_code": "select * from t where day >= '{{ var('from_day') }}'"}
    r = Registry(dim, _node("child", "dim"))  # `dim` is `full`: a default window is not in `--vars`
    r.track("child")
    r.read_parents("dim")
    assert r.record("child") == []
    assert r.record("dim", "child") == []  # nor when this run builds it: it can have a default of its own


def test_the_days_with_rows_come_from_partitions_on_bigquery_and_from_the_column_elsewhere() -> None:
    node = _node("events")
    (sql,) = Registry(node).h.call_macro("days_with_rows_sql", [node])
    assert "INFORMATION_SCHEMA.PARTITIONS" in sql and "p.partition_id >= '20260101'" in sql
    assert "p.partition_id <= '20260111'" in sql  # a row dated 9999-12-31 would hide the last day loaded
    (sql,) = Registry(node, _node("other"), adapter_type="snowflake").h.call_macro("days_with_rows_sql", [node, _node("other")])
    assert sql.count("CAST(MAX(day) AS TEXT)") == 2 and sql.count(" UNION ALL ") == 1
    assert "day >= '2026-01-01' AND day < '2026-01-12'" in sql


def test_without_interval_vars_no_run_looks_at_the_intervals_table() -> None:
    r = Registry(_node("events"))
    r.h.existing_relations |= {("proj", "phys", t) for t in ("_releases", "_intervals")}
    seen = []
    current = [SimpleNamespace(name=n) for n in ("schema_key", "build_quality", "sealed_at")]
    r.h.adapter_extras["get_columns_in_relation"] = lambda rel: (seen.append(rel.identifier), current)[1]
    r.h.call_macro("migrate_registry_if_old", None, "phys")
    assert seen == ["_releases", "_intervals"] and any("run_id" in q for q in r.h.executed_queries)  # cut off after `origin`
    r.h.call_macro("migrate_registry_if_old", None, "phys")  # e.g. for the next view
    assert seen == ["_releases", "_intervals", "_releases"]
    seen.clear()
    r.h.executed_queries.clear()
    r.h.call_macro("this_run").clear()
    del r.h.vars_dict["dbt_virtual"]["interval_vars"]
    r.h.call_macro("migrate_registry_if_old", None, "phys")
    assert seen == ["_releases"] and not r.h.executed_queries


def test_only_a_call_of_the_window_var_makes_a_table_incomplete_also_through_an_ephemeral_model() -> None:
    dim = _node("dim", interval=False) | {"raw_code": "select id, from_day from t"}  # a column with the var's name
    r = Registry(dim, _node("child", "dim"))
    r.track("child")
    r.read_parents("dim")
    assert r.record("child") == [("child", "01", "11")]
    eph = _node("eph", interval=False) | {"raw_code": "select * from t where day >= '{{ var( \"from_day\" ) }}'"}
    eph["config"]["materialized"] = "ephemeral"
    r = Registry(_node("dim", "eph", interval=False), eph, _node("child", "dim"))
    r.track("child")
    r.read_parents("dim")
    assert r.record("child") == []


def test_inputs_are_checked_when_leases_are_off() -> None:
    r = Registry(_node("events"), from_day="yesterday", to_day="2026-01-04")
    r.h.vars_dict["dbt_virtual"]["build_lease_minutes"] = 0
    with pytest.raises(RuntimeError, match="is not a date"):
        r.h.call_macro("acquire_run_leases")


def test_a_clone_of_a_table_without_days_starts_after_its_first_day() -> None:
    r = Registry(_node("events"))
    r.first_day, r.last_day = "2026-01-04", "2026-01-08"
    assert _inherit(r) == [("inherited", "05", "08")]  # the first day can hold only its last hours


def test_a_parent_that_was_partial_when_the_run_started_records_nothing() -> None:
    r = Registry(_node("dim", interval=False), _node("child", "dim"))
    r.track("child")
    r.pointers["dim"] = "partial"
    r.read_parents("dim")
    r.pointers["dim"] = "full"
    assert r.record("child") == []
    r.read_parents("dim")
    assert r.record("child") == [("child", "01", "11")]


@pytest.mark.parametrize(
    ("first", "last", "recorded"),
    [("2026-01-01", "2026-01-11", ("01", "11")),
     ("2026-01-08", "2026-01-11", ("09", "11")),  # a start of its own, e.g. var('from_day', none) or '2026-01-08'
     ("2026-01-01", "2026-01-05", ("01", "05")),
     ("2026-01-04", "2026-01-05", None),
     ("2025-12-31 23:00:00+00", "2026-01-05", ("01", "05")),  # midnight of `start` in a session at +01
     (None, None, None)],
)
def test_a_run_without_a_window_records_only_the_days_between_its_first_and_last_row(first, last, recorded) -> None:
    r = Registry(_node("events"))
    r.track("events")
    r.first_day, r.last_day = first, last
    assert r.record("events") == ([("events", *recorded)] if recorded else [])
    # With a window, a day without rows was written and is empty.
    r = Registry(_node("events"), from_day="2026-01-01", to_day="2026-01-11")
    r.track("events")
    r.first_day, r.last_day = first, last
    assert r.record("events") == [("events", "01", "11")]


def test_a_failed_model_and_a_partial_parent_record_nothing() -> None:
    r = Registry(_node("events"))
    r.track("events")
    assert r.record("events", status="error") == []
    # Its table may not exist: reading the days with rows would stop the end of the run.
    assert not [q for q in r.h.executed_queries if "AS last_day" in q]
    r = Registry(_node("dim", interval=False), _node("child", "dim"))
    r.track("child")
    r.pointers["dim"] = "partial"
    assert r.record("dim", "child") == []


def _inherit(r: Registry, change=lambda: None, has_days: bool = True) -> list[tuple]:
    r.h.existing_relations = {("proj", "phys", "_intervals")}
    r.h.adapter_extras["get_columns_in_relation"] = lambda rel: [SimpleNamespace(name="run_id")] if has_days else []
    node = r.h.graph["nodes"]["model.p.events"]
    info = {"phys": {"registered": {}, "base_map": {"events": "phys.events__old"},
                     "base_loc": {"cross": False, "schema": "phys", "database": "proj"}}}
    sources = r.h.call_macro("clone_source_days", [node], info)
    change()
    r.h.call_macro("inherit_intervals", [[node, "events__old"]], sources)
    return [row[1:] for row in r.written() if row[1] != "tracked"]


def test_a_clone_inherits_only_days_no_run_wrote_while_it_was_made() -> None:
    r = Registry(_node("events"))
    r.days = [("phys.events__old", "tracked", "", "", "t0", None, None),
              ("phys.events__old", "built", "2026-01-01", "2026-01-06", "t1", None, None)]

    def write() -> None:
        r.days[1:] = [("phys.events__old", "built", "2026-01-01", "2026-01-05", "t1", None, None),
                      ("phys.events__old", "built", "2026-01-05", "2026-01-06", "t2", None, None)]

    assert _inherit(r, write) == [("inherited", "01", "05")]


@pytest.mark.parametrize(
    ("last_day", "modified", "end"),
    [("2026-01-08", UTC, "08"),  # registered, promoted or cloned later: the rows say how far it goes
     ("2026-01-11", UTC, "11"),
     ("20260108", UTC, "08"),
     ("2026-01-08", "2026-01-05 00:00:00+00:00", "05"),
     (None, UTC, None)],
)
def test_a_clone_of_a_table_without_days_inherits_up_to_the_last_day_it_has_rows_for(last_day, modified, end) -> None:
    r = Registry(_node("events"))
    r.created, r.last_day = {"events__old": "1700", "events__fp": "1800"}, last_day
    answer = r.h.query_executor
    r.h.query_executor = lambda sql: ([(t, c, modified) for t, c in r.created.items()], None) if "__TABLES__" in sql else answer(sql)
    assert _inherit(r, has_days=False) == ([("inherited", "01", end)] if end else [])
    assert "'1800'" in r.dml("INSERT")[0] or not end


def test_snowflake_reads_table_times_in_utc() -> None:
    r = Registry(_node("events"), adapter_type="snowflake")
    sql = r.h.call_macro("table_times_sql", "db", "phys", ["Events__fp"])
    assert "CONVERT_TIMEZONE('UTC', created)" in sql and "LOWER(table_name) IN ('events__fp')" in sql
    r.h.query_executor = lambda sql: ([("EVENTS__FP", "2026-01-01 00:00:00.000", None)], None)
    times = r.h.call_macro("table_times", [FakeRelation("db", "phys", "Events__fp")])
    assert times["phys.Events__fp"]["created"] == "2026-01-01 00:00:00.000"


def test_state_export_reads_no_days_without_interval_vars() -> None:
    r = Registry(_node("events"))
    r.h.existing_relations |= {("proj", "phys", t) for t in ("_environments", "_releases", "_intervals")}
    r.h.macro_overrides["migrate_registry_if_old"] = lambda location=None, phys_schema=None: ""
    r.h.call_macro("virtual_export_state", "staging", with_days=False)  # `dbt-virtual run`
    assert not [q for q in r.h.executed_queries if "_intervals" in q]
    del r.h.vars_dict["dbt_virtual"]["interval_vars"]
    r.h.call_macro("virtual_export_state", "staging")
    assert not [q for q in r.h.executed_queries if "_intervals" in q]
