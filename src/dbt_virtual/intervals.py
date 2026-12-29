"""How a windowed table of each model can be completed: the fill kinds of the interval tracking spec.

`docs/specs/20261229_interval_tracking.md`, section 1. Nothing is filled yet: `plan` shows the kind, and a
declaration that the package can see is wrong is refused.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any

from dbt_virtual.fingerprint import is_virtual_node

INTERVAL, REBUILD, PREVIEW_ONLY = "interval", "rebuild", "preview_only"

_JINJA_RE = re.compile(r"\{\{.*?\}\}|\{%.*?%\}", re.DOTALL)
_JINJA_COMMENT_RE = re.compile(r"\{#.*?#\}", re.DOTALL)
_STRING_RE = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"")
_THIS_RE = re.compile(r"(?<![\w.])this(?!\w)")


@dataclass(frozen=True)
class IntervalConfig:
    """`meta.dbt_virtual.interval` of a model: it replaces whole days of `column`, from `start` on."""

    column: str
    start: date
    lookback: int = 0


class IntervalConfigError(ValueError):
    """A model declares `interval` and cannot be completed day by day."""


def _declaration(node: dict[str, Any]) -> Any:
    config = node.get("config") or {}
    meta = config.get("meta") or node.get("meta") or {}
    return (meta.get("dbt_virtual") or {}).get("interval")


def _reads_itself(sql: str) -> bool:
    """True when `this` is used in Jinja. A column or a string that is spelled `this` does not count."""
    code = _JINJA_COMMENT_RE.sub(" ", sql)
    return any(_THIS_RE.search(_STRING_RE.sub("''", tag)) for tag in _JINJA_RE.findall(code))


def _hook_sql(config: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for key in ("pre-hook", "post-hook", "pre_hook", "post_hook"):
        hooks = config.get(key) or []
        for hook in hooks if isinstance(hooks, list) else [hooks]:
            sql = str(hook.get("sql", "") if isinstance(hook, dict) else hook)
            if "dbt_virtual." not in sql:  # the package's own hooks
                found.append(sql)
    return found


def _tracked_by_companion_state(node: dict[str, Any], companion_state: Any) -> bool:
    """As `companion_applies`: an entry without `models` or `tag` tracks every virtual incremental model."""
    entries = companion_state if isinstance(companion_state, list) else [companion_state]
    for entry in entries:
        if not entry:
            continue
        options = entry if isinstance(entry, dict) else {}
        if options.get("models"):
            if node.get("name") in options["models"]:
                return True
        elif not options.get("tag") or options["tag"] in (node.get("tags") or []):
            return True
    return False


def interval_config(node: dict[str, Any], *, companion_state: Any = None) -> IntervalConfig | None:
    """The model's declaration, checked; None without one. Raises `IntervalConfigError`."""
    declared = _declaration(node)
    if declared is None:
        return None
    name = node.get("name")

    def refuse(reason: str) -> IntervalConfigError:
        return IntervalConfigError(f"Model '{name}' cannot declare `interval`: {reason}.")

    config = node.get("config") or {}
    if config.get("materialized") != "incremental":
        raise refuse("only incremental models are filled day by day")
    if not isinstance(declared, dict) or not declared.get("column") or not declared.get("start"):
        raise refuse("it needs `column` and `start`")
    column = str(declared["column"])
    try:
        start = date.fromisoformat(str(declared["start"]))
    except ValueError:
        raise refuse(f"`start` is not a date (YYYY-MM-DD): {declared['start']!r}") from None
    lookback = declared.get("lookback", 0)
    if isinstance(lookback, bool) or not isinstance(lookback, int) or lookback < 0:
        raise refuse("`lookback` is a number of days, 0 or more")

    strategy = config.get("incremental_strategy")
    if strategy == "insert_overwrite":
        partition = config.get("partition_by")
        if not isinstance(partition, dict):
            partition = {"field": partition}
        if str(partition.get("field") or "").lower() != column.lower():
            raise refuse(f"`insert_overwrite` must be partitioned by `{column}`")
        if str(partition.get("granularity") or "day").lower() != "day":
            raise refuse("its partitions are not days")
    elif strategy == "delete+insert":
        key = config.get("unique_key")
        keys = key if isinstance(key, list) else [key]
        if [str(k).lower() for k in keys] != [column.lower()]:
            raise refuse(f"`delete+insert` must use `{column}` as its only `unique_key`, so it replaces whole days")
    else:
        raise refuse(
            f"the strategy {strategy or 'of the adapter (not set)'} does not replace whole days; "
            "use `insert_overwrite` or `delete+insert`"
        )
    if config.get("partition_expiration_days") not in (None, ""):
        raise refuse("`partition_expiration_days` would drop days that stay recorded")
    raw = str(node.get("raw_code") or node.get("raw_sql") or "")
    if _reads_itself(raw) or any(_reads_itself(sql) for sql in _hook_sql(config)):
        raise refuse("it reads its own table (`this`), so the order in which days are built would matter")
    if _tracked_by_companion_state(node, companion_state):
        raise refuse("companion state decides its window")
    return IntervalConfig(column=column, start=start, lookback=lookback)


def fill_kinds(manifest: dict[str, Any], *, companion_state: Any = None) -> dict[str, str]:
    """`unique_id -> fill kind` for the virtual table and incremental models."""
    kinds: dict[str, str] = {}
    problems: list[str] = []
    for uid, node in sorted((manifest.get("nodes") or {}).items()):
        if not is_virtual_node(node):
            continue
        materialized = (node.get("config") or {}).get("materialized")
        try:
            declared = interval_config(node, companion_state=companion_state)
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


def below_unmanaged(manifest: dict[str, Any], uid: str) -> bool:
    """True when a model or snapshot above `uid` is not built by dbt-virtual, so `interval` records nothing."""
    nodes = manifest.get("nodes") or {}
    todo, seen = [uid], set()
    while todo:
        for parent_id in ((nodes.get(todo.pop()) or {}).get("depends_on") or {}).get("nodes") or []:
            parent = nodes.get(parent_id)
            if parent is None or parent_id in seen:
                continue
            seen.add(parent_id)
            kind = parent.get("resource_type")
            ephemeral = (parent.get("config") or {}).get("materialized") == "ephemeral"
            if kind == "snapshot" or (kind == "model" and not ephemeral and not is_virtual_node(parent)):
                return True
            if kind == "model":
                todo.append(parent_id)
    return False
