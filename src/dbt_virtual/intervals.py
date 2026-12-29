"""How a windowed table of each model can be completed: the fill kinds of the interval tracking spec.

`docs/specs/20261229_interval_tracking.md`, section 1. Nothing is filled yet: `plan` shows the kind, and a
declaration that the package can see is wrong is refused.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from dbt_virtual.fingerprint import is_virtual_node

INTERVAL, REBUILD, PREVIEW_ONLY = "interval", "rebuild", "preview_only"

# Comments, and `{% raw %}` blocks: Jinja does not run what is inside.
_NOT_JINJA_RE = re.compile(r"\{#.*?#\}|\{%-?\s*raw\s*-?%\}.*?\{%-?\s*endraw\s*-?%\}", re.DOTALL)
_JINJA_TOKEN_RE = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"|\{\{|\{%|\}\}|%\}|[{}]|(?<![\w.])this(?!\w|\s*=(?!=))", re.DOTALL)
_JINJA_OPEN_RE = re.compile(r"\{\{|\{%")
_PACKAGE_HOOK_RE = re.compile(r"\s*\{\{-?\s*dbt_virtual\.\w+\((?:[^(){};]|\([^(){};]*\))*\)\s*-?\}\}\s*;?\s*")
_PYTHON_THIS_RE = re.compile(r"\bdbt\s*\.\s*this\b")
# Where `insert_overwrite` replaces only the partitions the query returns. On Snowflake it replaces the whole table.
_OVERWRITES_PARTITIONS = {"bigquery", "databricks", "spark"}


@dataclass(frozen=True)
class IntervalConfig:
    """`meta.dbt_virtual.interval` of a model: it replaces whole days of `column`, from `start` on."""

    column: str
    start: date
    lookback: int = 0


class IntervalConfigError(ValueError):
    """A model declares `interval` and cannot be completed day by day."""


_MISSING = object()


def _declaration(node: dict[str, Any]) -> Any:
    """What the model declares; `_MISSING` when it declares nothing, and an empty value as it is."""
    config = node.get("config") or {}
    meta = config.get("meta") or node.get("meta") or {}
    package = meta.get("dbt_virtual", {}) if isinstance(meta, dict) else {}
    if not isinstance(package, dict):
        raise IntervalConfigError(f"Model '{node.get('name')}': `meta.dbt_virtual` must be a mapping, not {package!r}.")
    return package.get("interval", _MISSING)


def _reads_itself(sql: str) -> bool:
    """True when `this` is used in Jinja. A column or a string that is spelled `this` does not count."""
    code = _NOT_JINJA_RE.sub(" ", sql)
    position = 0
    while opening := _JINJA_OPEN_RE.search(code, position):
        closing, depth, position = "}}" if opening.group() == "{{" else "%}", 0, opening.end()
        while token := _JINJA_TOKEN_RE.search(code, position):
            text, position = token.group(), token.end()
            if text == "this":
                return True
            if depth == 0 and text == closing:
                break
            if text[0] in "{}":  # a dict inside the tag; `}}` can close two of them, or one and then the tag
                step = 1 if text[0] == "{" else -1
                depth, position = depth + step, token.start() + 1
        else:
            break
    return False


def _hook_sql(config: dict[str, Any]) -> list[str]:
    """The model's hooks, except those that only call one macro of this package."""
    found: list[str] = []
    for key in ("pre-hook", "post-hook", "pre_hook", "post_hook"):
        hooks = config.get(key) or []
        for hook in hooks if isinstance(hooks, list) else [hooks]:
            sql = str(hook.get("sql", "") if isinstance(hook, dict) else hook)
            if not _PACKAGE_HOOK_RE.fullmatch(sql):
                found.append(sql)
    return found


def _declared_type(node: dict[str, Any], column: str) -> str:
    """The `data_type` that the model's `columns` give `column`; a date when they give none."""
    for name, details in (node.get("columns") or {}).items():
        if str(name).lower() == column.lower():
            return str((details or {}).get("data_type") or "date").lower()
    return "date"


def _day_column_problem(node: dict[str, Any], column: str, strategy: Any, adapter_type: str) -> str | None:
    """Why this strategy does not replace whole days of `column`, or None."""
    config = node.get("config") or {}
    if strategy == "insert_overwrite":
        if adapter_type not in _OVERWRITES_PARTITIONS:
            return f"on {adapter_type}, `insert_overwrite` does not replace only the days the query returns"
        partition = config.get("partition_by")
        if isinstance(partition, list) and len(partition) == 1:
            partition = partition[0]
        if not isinstance(partition, dict):
            partition = {"field": partition}
        if str(partition.get("field") or "").lower() != column.lower():
            return f"`insert_overwrite` must be partitioned by `{column}`"
        data_type = str(partition.get("data_type") or "date").lower()
        if (
            partition.get("range")
            or data_type not in {"date", "timestamp", "datetime"}
            or str(partition.get("granularity") or "day").lower() != "day"
        ):
            return "its partitions are not days"
        if config.get("partitions"):
            return "with a fixed list of `partitions`, a day outside the list is added again and not replaced"
        if adapter_type != "bigquery" and _declared_type(node, column) != "date":
            return f"`{column}` is not a date, and each of its values is a partition"
        return None
    if strategy == "delete+insert":
        key = config.get("unique_key")
        keys = key if isinstance(key, list) else [key]
        if [str(k).lower() for k in keys] != [column.lower()]:
            return f"`delete+insert` must use `{column}` as its only `unique_key`, so it replaces whole days"
        if config.get("incremental_predicates") or config.get("predicates"):
            return "`incremental_predicates` can leave old rows of a day that is written again"
        if (data_type := _declared_type(node, column)) != "date":
            return f"`delete+insert` replaces equal values, and `{column}` is a {data_type}, not a date"
        return None
    return (
        f"the strategy {strategy or 'of the adapter (not set)'} does not replace whole days; "
        "use `insert_overwrite` or `delete+insert`"
    )


def _tracked_by_companion_state(node: dict[str, Any], companion_state: Any) -> bool:
    """As `companion_applies`: an entry without `models` or `tag` tracks every virtual incremental model."""
    entries = companion_state if isinstance(companion_state, list) else [companion_state]
    for entry in entries:
        if not entry:
            continue
        options = entry if isinstance(entry, dict) else {}
        if "{{" in f"{options.get('models')}{options.get('tag')}" or isinstance(entry, str) and "{{" in entry:
            raise ValueError("`companion_state` picks its models with Jinja, so whether it tracks this one cannot be checked")
        if options.get("models"):
            if node.get("name") in options["models"]:
                return True
        elif not options.get("tag") or options["tag"] in (node.get("tags") or []):
            return True
    return False


def interval_vars(package_vars: dict[str, Any]) -> tuple[str, str] | None:
    """`vars.dbt_virtual.interval_vars`, checked: the names of the vars that carry the window."""
    declared = package_vars.get("interval_vars")
    if declared is None:
        return None
    names = [declared.get("start"), declared.get("end")] if isinstance(declared, dict) else []
    if (
        not names
        or set(declared) != {"start", "end"}
        or not all(isinstance(n, str) and re.fullmatch(r"\w+", n) for n in names)
        or names[0] == names[1]
    ):
        raise IntervalConfigError(
            f"vars.dbt_virtual.interval_vars must be {{start: <var name>, end: <another var name>}}, not {declared!r}."
        )
    return names[0], names[1]


def interval_writers(package_vars: dict[str, Any]) -> list[str] | None:
    """`vars.dbt_virtual.interval_writers`, checked: environment names, in the order in which they own a table."""
    declared = package_vars.get("interval_writers")
    if declared is None:
        return None
    if not isinstance(declared, list) or not all(isinstance(e, str) and e for e in declared):
        raise IntervalConfigError(
            f"vars.dbt_virtual.interval_writers must be a list of environment names, not {declared!r}."
        )
    return declared


def merge_ranges(ranges: list[list[str]]) -> list[tuple[date, date]]:
    """`[start, end)` day ranges as the fewest continuous ones that cover the same days."""
    merged: list[tuple[date, date]] = []
    for start, end in sorted((date.fromisoformat(a), date.fromisoformat(b)) for a, b in ranges):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def interval_config(
    node: dict[str, Any], *, companion_state: Any = None, adapter_type: str = "bigquery"
) -> IntervalConfig | None:
    """The model's declaration, checked; None without one. Raises `IntervalConfigError`."""
    declared = _declaration(node)
    if declared is _MISSING:
        return None
    name = node.get("name")

    def refuse(reason: str) -> IntervalConfigError:
        return IntervalConfigError(f"Model '{name}' cannot declare `interval`: {reason}.")

    config = node.get("config") or {}
    if config.get("materialized") != "incremental":
        raise refuse("only incremental models are filled day by day")
    if not isinstance(declared, dict) or not declared.get("column") or not declared.get("start"):
        raise refuse("it needs `column` and `start`")
    unknown = sorted(str(key) for key in set(declared) - {"column", "start", "lookback"})
    if unknown:
        raise refuse(f"unknown setting(s) {', '.join(unknown)}; it takes `column`, `start` and `lookback`")
    column = str(declared["column"])
    try:
        start = datetime.strptime(str(declared["start"]), "%Y-%m-%d").date()
        if start.isoformat() != str(declared["start"]):
            raise ValueError
    except ValueError:
        raise refuse(f"`start` is not a date (YYYY-MM-DD): {declared['start']!r}") from None
    lookback = declared.get("lookback", 0)
    if isinstance(lookback, bool) or not isinstance(lookback, int) or lookback < 0:
        raise refuse("`lookback` is a number of days, 0 or more")

    problem = _day_column_problem(node, column, config.get("incremental_strategy"), adapter_type)
    if problem:
        raise refuse(problem)
    if config.get("partition_expiration_days") not in (None, ""):
        raise refuse("`partition_expiration_days` would drop days that stay recorded")
    raw = str(node.get("raw_code") or node.get("raw_sql") or "")
    reads_itself = _PYTHON_THIS_RE.search(raw) if node.get("language") == "python" else _reads_itself(raw)
    if reads_itself or any(_reads_itself(sql) for sql in _hook_sql(config)):
        raise refuse("it reads its own table (`this`), so the order in which days are built would matter")
    try:
        tracked = _tracked_by_companion_state(node, companion_state)
    except ValueError as exc:
        raise refuse(str(exc)) from exc
    if tracked:
        raise refuse("companion state decides its window")
    return IntervalConfig(column=column, start=start, lookback=lookback)


def fill_kinds(manifest: dict[str, Any], *, companion_state: Any = None) -> dict[str, str]:
    """`unique_id -> fill kind` for the virtual table and incremental models."""
    adapter_type = str((manifest.get("metadata") or {}).get("adapter_type") or "bigquery").removeprefix("dbt-")
    kinds: dict[str, str] = {}
    problems: list[str] = []
    for uid, node in sorted((manifest.get("nodes") or {}).items()):
        if not is_virtual_node(node):
            continue
        materialized = (node.get("config") or {}).get("materialized")
        try:
            declared = interval_config(node, companion_state=companion_state, adapter_type=adapter_type)
        except IntervalConfigError as exc:
            problems.append(str(exc))
            continue
        if declared is not None:
            kinds[uid] = INTERVAL
        elif materialized == "table":
            kinds[uid] = REBUILD
        elif materialized == "incremental":
            kinds[uid] = PREVIEW_ONLY
    if problems:
        raise IntervalConfigError("\n".join(problems))
    return kinds
