"""The day arithmetic of `macros/lifecycle/intervals.sql`, rendered with Jinja alone."""

from __future__ import annotations

import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import jinja2

SOURCE = (Path(__file__).resolve().parent.parent / "macros" / "lifecycle" / "intervals.sql").read_text("utf-8")


class _Return(Exception):
    def __init__(self, value: Any) -> None:
        self.value = value


def _return(value: Any) -> None:
    raise _Return(value)


def _macros() -> SimpleNamespace:
    env = jinja2.Environment(extensions=["jinja2.ext.do"])
    space = SimpleNamespace()
    env.globals.update({"return": _return, "dbt_virtual": space, "modules": SimpleNamespace(datetime=datetime)})
    module = env.from_string(SOURCE).module
    for name in dir(module):
        macro = getattr(module, name)
        if isinstance(macro, jinja2.runtime.Macro):

            def call(*args: Any, _macro: Any = macro, **kwargs: Any) -> Any:
                try:
                    return _macro(*args, **kwargs)
                except _Return as done:
                    return done.value

            setattr(space, name, call)
    return space


def count(rows: list, parent_rows: list, lookback: int, today: str) -> list:
    return _macros().days_that_count(rows, parent_rows, lookback, today)


def test_missing_days_and_their_description() -> None:
    space = _macros()
    missing = space.missing_days("2026-01-01", "2026-01-11", [["2026-01-02", "2026-01-04"], ["2026-01-05", "2026-01-20"]])
    assert missing == [["2026-01-01", "2026-01-02"], ["2026-01-04", "2026-01-05"]]
    assert space.describe_days(missing) == "2026-01-01, 2026-01-04 (2 day(s))"


def test_a_day_that_left_the_lookback_counts_only_if_built_late_enough() -> None:
    """The rule itself: see `days_that_count`."""
    rows = [{"origin": "built", "start": "2026-01-01", "end": "2026-01-11", "recorded_at": "2026-01-11 10:00:00", "created_at": None}]
    assert count(rows, [], 3, "2026-01-11") == [["2026-01-01", "2026-01-11"]]
    # A month later, the last days of that build were never built again after their late data.
    assert count(rows, [], 3, "2026-02-10") == [["2026-01-01", "2026-01-09"]]
    parent = [{"start": "2026-01-02", "end": "2026-01-03", "recorded_at": "2026-01-12 00:00:00"}]
    assert count(rows, parent, 3, "2026-01-11") == [["2026-01-01", "2026-01-02"], ["2026-01-06", "2026-01-11"]]
