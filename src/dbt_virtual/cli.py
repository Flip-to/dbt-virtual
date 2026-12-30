"""CLI entry point for dbt-virtual (plan, build, run, promote, rollback, diff, audit, status, gc, init-env, drop-env)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from collections.abc import Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import ClassVar

from dbt_virtual import __version__
from dbt_virtual.fingerprint import (
    MissingCompiledCodeError,
    NodeFingerprint,
    compute_manifest_fingerprints,
    explain_fingerprint,
    is_virtual_node,
    renamed,
    set_virtual_materializations,
    write_fingerprints_file,
)
from dbt_virtual.intervals import (
    INTERVAL,
    IntervalConfigError,
    fill_kinds,
    interval_vars,
    interval_writers,
    merge_ranges,
)
from dbt_virtual.planner import (
    NodePlanAction,
    classify_plan_actions,
    compute_dbt_select_for_build,
    diff_manifests,
)


def _load_manifest(project_dir: Path, manifest_override: str | None = None) -> dict:
    manifest_path = (
        Path(manifest_override).resolve()
        if manifest_override
        else project_dir / "target" / "manifest.json"
    )
    if not manifest_path.exists():
        raise FileNotFoundError(
            f"Manifest not found at {manifest_path}. Run `dbt compile` or omit `--skip-compile`."
        )
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def _fingerprints(manifest: dict, ns: argparse.Namespace) -> dict:
    """Fingerprints for the manifest; exits 2 with a hint when it was parsed, not compiled."""
    try:
        return compute_manifest_fingerprints(
            manifest,
            known_schemas=getattr(ns, "known_schemas", None) or [],
            hash_compiled_ancestors=getattr(ns, "hash_compiled_ancestors", False),
        )
    except MissingCompiledCodeError as exc:
        raise SystemExit(f"dbt-virtual: {exc}") from exc


# The two dates an `interval` model is hashed with (`fingerprint_without_interval_vars`). Any pair works, as long as
# it never changes: a change renames every such table.
_NEUTRAL_DATES = ("2000-01-01", "2000-01-02")


def _without_interval_dates(
    manifest: dict, project_dir: Path, compile_args: list[str], user_vars: dict[str, object]
) -> tuple[dict, set[str]]:
    """`manifest` as the fingerprints read it, and the `interval` models whose dates it leaves out
    (DECISION(interval_models_are_hashed_with_fixed_dates)).

    With `fingerprint_without_interval_vars` those models get the SQL of a second compile with two fixed dates, so
    the window that a run is given does not change their table. Below a model that is not virtual, `interval` has
    no effect and the dates stay.
    """
    package_vars = _effective_package_vars(project_dir, user_vars)
    switch = package_vars.get("fingerprint_without_interval_vars")
    if str(switch).strip().lower() not in ("true", "1", "yes"):
        return manifest, set()
    try:
        names = interval_vars(package_vars)
        kinds = fill_kinds(manifest, companion_state=package_vars.get("companion_state"))
    except IntervalConfigError as exc:
        raise SystemExit(f"dbt-virtual: {exc}") from exc
    if names is None:
        raise SystemExit("dbt-virtual: fingerprint_without_interval_vars needs vars.dbt_virtual.interval_vars.")
    outside = _not_virtual(manifest, {uid: None for uid, node in manifest["nodes"].items() if is_virtual_node(node)})
    dateless = {uid for uid, kind in kinds.items() if kind == INTERVAL and not _ancestors(manifest, uid) & outside}
    if not dateless:
        return manifest, set()
    neutral_vars = {**user_vars, **dict(zip(names, _NEUTRAL_DATES, strict=True))}
    args = _strip_option(compile_args, "--vars")
    target_path = project_dir / ".dbt_virtual" / "neutral"
    rc = _compile_quietly([*args, "--vars", json.dumps(neutral_vars), "--target-path", str(target_path)], project_dir)
    if rc != 0:
        raise SystemExit(rc)
    neutral = json.loads((target_path / "manifest.json").read_text(encoding="utf-8"))["nodes"]
    nodes = dict(manifest["nodes"])
    for uid in dateless:
        code = neutral[uid].get("compiled_code") or neutral[uid].get("compiled_sql")
        nodes[uid] = {**nodes[uid], "compiled_code": code, "compiled_sql": code}
    return {**manifest, "nodes": nodes}, dateless


def _load_state_file(
    state_path: str | None,
) -> tuple[dict[str, str], dict[str, str], set[str] | None, set[str] | None]:
    """Load an optional warehouse state snapshot (`dbt-virtual status --output`).

    Returns `env_state`, `base_env_state`, `existing_physical_tables` and
    `registered_physical_tables` (the last two are None when the snapshot lacks them).
    """
    if not state_path:
        return {}, {}, set(), None
    raw = json.loads(Path(state_path).read_text(encoding="utf-8"))
    env_state = dict(raw.get("env_state") or {})
    base_env_state = dict(raw.get("base_env_state") or {})
    existing_tables_raw = raw.get("existing_physical_tables")
    existing_tables = set(existing_tables_raw) if existing_tables_raw is not None else None
    registered_raw = raw.get("registered_physical_tables")
    registered = set(registered_raw) if registered_raw is not None else None
    return env_state, base_env_state, existing_tables, registered


# `YYYY-MM-DD` with or without a time, or `YYYYMMDD`.
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}(?:[ T].*)?|(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])")

_TABLE_TYPES = ("table", "incremental")


def _build_window(ns: argparse.Namespace, project_dir: Path) -> dict[str, str] | None:
    """The date window of a build in a PR environment; None without one.

    The values of the `partial_build_vars` given in `--vars`, and `--start` / `--end`. None as well in the base
    environment and the ones of `env_schemas`, with `--empty` or `_dbt_virtual_partial`, and when dbt_project.yml
    sets a window var that `--vars` does not: the window is then not known here.
    """
    user_vars = _user_vars(ns)
    names = _package_vars(project_dir).get("partial_build_vars")
    if not isinstance(names, list) or user_vars.get("_dbt_virtual_partial") or _dbt_flag_env("EMPTY"):
        return None
    window = {str(n): str(user_vars[n]) for n in names if user_vars.get(n) not in (None, "")}
    if not window or _project_var_names(project_dir) & (set(names) - set(user_vars)):
        return None
    for name in ("start", "end"):  # `plan` has neither option
        key = f"_dbt_virtual_{name}"
        if value := getattr(ns, name, None) or user_vars.get(key):
            window[key] = str(value)
    if ns.env in _listed_environments(project_dir):
        return None
    base_env = _base_environment(project_dir)
    return None if base_env is None or ns.env == base_env else window


def _looks_like_date(value: object) -> bool:
    """As the `looks_like_date` macro; lists and mappings are searched."""
    if isinstance(value, dict):
        return any(_looks_like_date(v) for v in value.values())
    if isinstance(value, list):
        return any(_looks_like_date(v) for v in value)
    return value is not None and bool(_DATE_RE.fullmatch(str(value).strip()))


def _has_window(ns: argparse.Namespace, project_dir: Path) -> bool:
    """True when this run may load only part of the data (`build_has_window` in the package)."""
    user_vars = _user_vars(ns)
    package = _package_vars(project_dir)
    if getattr(ns, "start", None) or getattr(ns, "end", None) or _dbt_flag_env("EMPTY"):
        return True
    if any(user_vars.get(f"_dbt_virtual_{name}") for name in ("partial", "start", "end")):
        return True
    partial_vars = package.get("partial_build_vars")
    if isinstance(partial_vars, list) and any(user_vars.get(n) not in (None, "") for n in partial_vars):
        return True
    complete = package.get("complete_build_vars")
    skip = {"dbt_virtual", *(complete if isinstance(complete, list) else [])}
    return any(
        _looks_like_date(value)
        for name, value in user_vars.items()
        if name not in skip and not str(name).startswith("_dbt_virtual_")
    )


def _window_key(window: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(window, sort_keys=True).encode()).hexdigest()[:16]


def _ancestors(manifest: dict, uid: str) -> set[str]:
    nodes = manifest.get("nodes") or {}
    found: set[str] = set()
    todo = [uid]
    while todo:
        for parent in ((nodes.get(todo.pop()) or {}).get("depends_on") or {}).get("nodes") or []:
            if parent not in found:
                found.add(parent)
                todo.append(parent)
    return found


def _rename_nodes(
    manifest: dict, fps: dict[str, NodeFingerprint], keys: dict[str, tuple[str, ...]]
) -> dict[str, NodeFingerprint]:
    """`fps` with the nodes in `keys` renamed. A view or routine over them changes too: with
    `ref_resolution: physical` its DDL names those tables, so it must be deployed again."""
    out = {uid: renamed(fp, *keys.get(uid, ())) for uid, fp in fps.items()}
    for uid, fp in fps.items():
        if fp.materialized not in _TABLE_TYPES:
            parents = sorted(out[p].physical_identifier for p in _ancestors(manifest, uid) & keys.keys())
            out[uid] = renamed(fp, *parents, *keys.get(uid, ()))
    return out


def _built_from_other_data(
    manifest: dict, fps: dict[str, NodeFingerprint], built: set[str], stale: set[str]
) -> set[str]:
    """The nodes in `built` that may not hold the whole window, so no other environment may take them for it.

    A name is shared only when every ancestor is built in this run or up to date. Not so: an ancestor in `stale`
    that this run leaves out, and any model or snapshot that is not virtual, because nothing here builds it or
    knows what it holds. A seed counts as up to date: no window changes it. The SQL of an ephemeral model is inlined,
    so only the ancestors of that model count.
    """
    unknown = {uid for uid in stale if uid not in built and fps[uid].materialized != "ephemeral"}
    unknown |= _not_virtual(manifest, fps)
    return {uid for uid in built if _ancestors(manifest, uid) & unknown}


def _not_virtual(manifest: dict, fps: dict[str, NodeFingerprint]) -> set[str]:
    """The models and snapshots that dbt-virtual does not build. The SQL of an ephemeral one is inlined."""
    return {
        uid
        for uid, node in (manifest.get("nodes") or {}).items()
        if uid not in fps
        and node.get("resource_type") in {"model", "snapshot"}
        and (node.get("config") or {}).get("materialized") != "ephemeral"
    }


def _plan(
    ns: argparse.Namespace,
    project_dir: Path,
    manifest: dict,
    fps: dict[str, NodeFingerprint],
    window: dict[str, str] | None,
    selected: set[str] | None = None,
    *,
    dateless: set[str] = frozenset(),
) -> tuple[dict[str, NodeFingerprint], dict[str, NodePlanAction]]:
    """The action per node, with the fingerprints it is planned for. `selected`: model names, None for all.

    TECH_DEBT(window_vars_change_fingerprints): the models a window does not affect get a table per window too,
    unless a complete table of the same code exists.
    """
    env_state, base_env_state, existing_tables, registered = _load_state_file(ns.state_file)
    partial = _load_state_names(ns.state_file, "partial_physical_tables")
    base_tables = _load_base_tables(ns.state_file)
    partial_objects = set() if _has_window(ns, project_dir) else _load_state_names(ns.state_file, "partial_objects")
    # The base environment's table of an `interval` model without dates in its name is that environment's to fill
    # (DECISION(one_writer_per_interval_table)), so no other environment builds into it: it is reused as it is.
    partial -= {
        fps[uid].physical_identifier for uid in dateless if base_env_state.get(fps[uid].name) == fps[uid].fingerprint
    }

    def classify(fps: dict[str, NodeFingerprint], same_window: set[str]) -> dict[str, NodePlanAction]:
        return classify_plan_actions(
            fps,
            env_state=env_state,
            base_env_state=base_env_state,
            existing_physical_tables=existing_tables,
            full_refresh=getattr(ns, "full_refresh", False),
            registered_physical_tables=registered,
            partial_physical_tables=partial - same_window,
            base_physical_tables=base_tables,
            partial_objects=partial_objects,
        )

    actions = classify(fps, set())
    if window is None:
        return fps, actions
    window_key = _window_key(window)
    keys: dict[str, tuple[str, ...]] = {
        uid: (window_key,)
        for uid, fp in fps.items()
        if fp.materialized in _TABLE_TYPES and actions[uid].action != "REUSE" and uid not in dateless
    }
    named = _rename_nodes(manifest, fps, keys)
    same_window = {named[uid].physical_identifier for uid in keys}
    actions = classify(named, same_window)
    stale = {uid for uid, act in actions.items() if act.action != "REUSE"}
    built = {uid for uid in stale if selected is None or fps[uid].name in selected}
    own = _built_from_other_data(manifest, fps, built, stale)
    if own:
        keys.update({uid: ((ns.env,) if uid in dateless else (window_key, ns.env)) for uid in own})
        named = _rename_nodes(manifest, fps, keys)
        actions = classify(named, same_window)
    return named, actions


def _load_state_names(state_path: str | None, key: str) -> set[str]:
    """A list of the state snapshot: `partial_physical_tables` or `partial_objects` (views and routines)."""
    if not state_path:
        return set()
    raw = json.loads(Path(state_path).read_text(encoding="utf-8"))
    return set(raw.get(key) or [])


def _load_base_tables(state_path: str | None) -> set[str]:
    """Physical tables in the base environment's own location (cross-project `physical_locations`)."""
    if not state_path:
        return set()
    raw = json.loads(Path(state_path).read_text(encoding="utf-8"))
    return set(raw.get("base_physical_tables") or [])


def _source_location_args(value: str | None) -> dict[str, object]:
    """`--source-location DATABASE.SCHEMA` as macro arguments (empty: use `physical_locations`).

    Split at the last dot: a BigQuery project id may contain dots (`example.com:proj`), a schema
    name cannot.
    """
    if not value:
        return {}
    database, dot, schema = value.rpartition(".")
    if not dot or not database or not schema:
        raise SystemExit(f"--source-location must be DATABASE.SCHEMA, got {value!r}")
    return {"source_database": database, "source_schema": schema}


# Same default as `get_config()` in macros/fingerprint/get_fingerprint.sql.
_DEFAULT_ENV_SCHEMAS = {"staging": "staging", "prod": "prod"}


def _project_vars(project_dir: Path) -> dict[str, object]:
    """`vars` of dbt_project.yml, unrendered; empty when it cannot be read."""
    try:
        import yaml

        project = yaml.safe_load((project_dir / "dbt_project.yml").read_text(encoding="utf-8")) or {}
        return dict(project.get("vars") or {})
    except Exception:  # noqa: BLE001 - no project file / unparsable: use the defaults
        return {}


def _package_vars(project_dir: Path) -> dict[str, object]:
    """`vars.dbt_virtual` of dbt_project.yml, unrendered."""
    values = _project_vars(project_dir).get("dbt_virtual")
    return dict(values) if isinstance(values, dict) else {}


def _project_var_names(project_dir: Path) -> set[str]:
    """Names set under `vars:` of dbt_project.yml, for every package or for one."""
    values = _project_vars(project_dir)
    return {str(k) for scope in (values, *values.values()) if isinstance(scope, dict) for k in scope}


def _listed_environments(project_dir: Path) -> set[str]:
    """The environments of `env_schemas`. DECISION(listed_envs_are_persistent)."""
    listed = _package_vars(project_dir).get("env_schemas", _DEFAULT_ENV_SCHEMAS)
    return set(listed) if isinstance(listed, dict) else set()


def _base_environment(project_dir: Path) -> str | None:
    """`vars.dbt_virtual.base_environment` (default `prod`), rendered like the macros render it.

    The value may be Jinja (`"{{ 'x' if target.name == 'y' else 'prod' }}"`); that is rendered with
    `dbt run-operation virtual_print_base_environment` (same target the promote operation uses).
    Returns None when a Jinja value cannot be rendered.
    """
    value = _package_vars(project_dir).get("base_environment")
    if not isinstance(value, str) or not value:
        return "prod"
    if "{{" not in value and "{%" not in value:
        return value
    result = _run_operation(project_dir, "virtual_print_base_environment")
    for line in (result.stdout or "").splitlines():
        if _BASE_ENV_MARKER in line:
            rendered = line.split(_BASE_ENV_MARKER, 1)[1].strip()
            if result.returncode == 0 and rendered:
                return rendered
    return None


_BASE_ENV_MARKER = "DBT_VIRTUAL_BASE_ENV:"


def _effective_package_vars(project_dir: Path, user_vars: dict[str, object]) -> dict[str, object]:
    """`vars.dbt_virtual`, from `--vars` first, then `dbt_project.yml`."""
    package_vars = user_vars.get("dbt_virtual")
    return package_vars if isinstance(package_vars, dict) else _package_vars(project_dir)


def _virtual_materializations(project_dir: Path, user_vars: dict[str, object]) -> list[str] | None:
    """`vars.dbt_virtual.virtual_materializations`, from `--vars` first, then `dbt_project.yml`."""
    value = _effective_package_vars(project_dir, user_vars).get("virtual_materializations")
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(v, str) and "{" not in v for v in value):
        raise SystemExit(
            "dbt-virtual: vars.dbt_virtual.virtual_materializations must be a list of "
            "materialization names, without Jinja"
        )
    return value


def _default_lock_owner() -> str:
    """A lease owner that is stable for one user on one machine, so a failed promote can be retried.

    TECH_DEBT(cli_lock_owner_shared_per_user_host): two processes of one user on one host share it,
    so they do not exclude each other (docs/tech_debt/cli_lock_owner_shared_per_user_host.md).
    """
    import getpass
    import socket

    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001 - no login name in some CI containers
        user = "unknown"
    return f"dbt-virtual-cli:{user}@{socket.gethostname()}"


def _dbt_target(ns: argparse.Namespace) -> str:
    """dbt profile target: `--target`, else the environment name (previous behaviour)."""
    return getattr(ns, "target", None) or ns.env


def _user_vars(ns: argparse.Namespace) -> dict[str, object]:
    """Extra dbt vars from `--vars`. dbt-virtual's own `_dbt_virtual_*` vars win."""
    return _parse_vars_arg(getattr(ns, "vars", None))


def _state_args(ns: argparse.Namespace) -> list[str]:
    args: list[str] = []
    if getattr(ns, "defer", False):
        args.append("--defer")
    if getattr(ns, "state", None):
        args.extend(["--state", ns.state])
    if getattr(ns, "defer_state", None):
        args.extend(["--defer-state", ns.defer_state])
    return args


def _compile_args(ns: argparse.Namespace) -> list[str]:
    """The `dbt compile` behind `plan`, `build` and `run`: same target, vars and deferral as the build."""
    args = ["compile", "--target", _dbt_target(ns), *_state_args(ns)]
    if _user_vars(ns):
        args.extend(["--vars", json.dumps(_user_vars(ns))])
    return args


_DEFAULT_TARGET: str | None = None


def _run_operation(
    project_dir: Path, macro: str, op_args: dict[str, object] | None = None, target: str | None = None
) -> subprocess.CompletedProcess[str]:
    """`dbt run-operation` with its output captured, on `target` or else the command's `--target`."""
    args = ["run-operation", macro]
    if op_args is not None:
        args += ["--args", json.dumps(op_args)]
    if target or _DEFAULT_TARGET:
        args += ["--target", str(target or _DEFAULT_TARGET)]
    return subprocess.run([*_dbt_command(), *args], cwd=project_dir, check=False, capture_output=True, text=True)


def _dbt_command() -> list[str]:
    """The dbt executable, or `python -m dbt.cli.main` when `dbt` is not on PATH."""
    return ["dbt"] if shutil.which("dbt") else [sys.executable, "-m", "dbt.cli.main"]


def _dbt_env(args: list[str]) -> dict[str, str] | None:
    """Environment for a dbt call. `compile` runs without `DBT_EMPTY`.

    `dbt compile --empty` (or `DBT_EMPTY=true`) wraps every `ref()` in
    `(select * from <ref> where false limit 0)`, so the compiled SQL, and with it every fingerprint,
    would depend on the flag. A build run with `--empty` must still target the fingerprints of the
    full build.
    """
    if args and args[0] == "compile" and "DBT_EMPTY" in os.environ:
        return {k: v for k, v in os.environ.items() if k != "DBT_EMPTY"}
    return None


def _run_dbt(args: list[str], project_dir: Path) -> int:
    # Commands without their own target (promote, rollback, status, gc, adopt, init/drop-env)
    # used the profile's default target, which is prod in some projects.
    if _DEFAULT_TARGET and "--target" not in args:
        args = [*args, "--target", _DEFAULT_TARGET]
    cmd = [*_dbt_command(), *args]
    result = subprocess.run(cmd, cwd=project_dir, check=False, env=_dbt_env(args))
    return result.returncode


def _run_locked_operation(
    args: list[str], project_dir: Path, *, env: str, op_args: dict[str, object]
) -> int:
    """Run a `run-operation` that takes the environment lease lock, and release the lock if it fails.

    A failed promote or rollback used to keep its lease until the TTL expired (15 minutes), so the
    retry needed `--no-lock`. Warehouse errors cannot be caught in Jinja, hence the release here.
    """
    rc = _run_dbt(args, project_dir)
    if rc != 0 and op_args.get("lock"):
        release = {"env": env, "owner": op_args["lock_owner"]}
        release_rc = _run_dbt(
            ["run-operation", "virtual_release_lock", "--args", json.dumps(release)], project_dir
        )
        if release_rc != 0:
            print(
                f"dbt-virtual: could not release the lock of '{env}' after the failure; "
                "it expires by itself (15 minutes).",
                file=sys.stderr,
            )
    return rc


def _compile_quietly(args: list[str], project_dir: Path) -> int:
    """`dbt compile` whose output never reaches stdout (machine-readable output must stay clean)."""
    result = subprocess.run(
        [*_dbt_command(), *args],
        cwd=project_dir,
        check=False,
        env=_dbt_env(args),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if result.returncode != 0:
        sys.stderr.write(result.stdout or "")
    return result.returncode


def _fps_by_name(fps: dict) -> dict[str, str]:
    return {fp.name: fp.fingerprint for fp in fps.values()}


# --- `dbt-virtual dbt <args>`: run any dbt command with CLI fingerprints -----------------------

# dbt commands that neither need a compiled project nor build anything named by fingerprints.
_NO_FINGERPRINT_COMMANDS = {"deps", "clean", "init", "debug", "parse"}
_DBT_COMMANDS = {
    "build", "run", "test", "compile", "ls", "list", "seed", "snapshot", "run-operation", "docs",
    "show", "clone", "retry", "source",
} | _NO_FINGERPRINT_COMMANDS  # fmt: skip
_CACHE_SKIP_DIRS = {"target", "logs", ".dbt_virtual", ".git", ".venv", "venv", "node_modules", "__pycache__"}


def _option_value(args: list[str], names: tuple[str, ...]) -> str | None:
    """Value of the last `--name value` / `--name=value` among `args`, or None."""
    value = None
    for i, arg in enumerate(args):
        for name in names:
            if arg == name and i + 1 < len(args):
                value = args[i + 1]
            elif arg.startswith(name + "=") and name.startswith("--"):
                value = arg.split("=", 1)[1]
    return value


def _strip_option(args: list[str], name: str) -> list[str]:
    out: list[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg == name:
            skip = True
        elif not arg.startswith(name + "="):
            out.append(arg)
    return out


def _dbt_option_env(name: str) -> str | None:
    """The environment variable of a dbt option; dbt prefers the `DBT_ENGINE_` spelling."""
    return os.environ.get(f"DBT_ENGINE_{name}") or os.environ.get(f"DBT_{name}")


def _dbt_flag_env(name: str) -> bool:
    return (_dbt_option_env(name) or "").lower() in ("1", "true", "t", "yes", "y", "on")


def _deferral_args(args: list[str]) -> list[str]:
    """The options among `args` that decide which relation dbt's `ref()` resolves to."""
    out = [a for a in args if a in ("--defer", "--no-defer")]
    for flag in ("--state", "--defer-state"):
        value = _option_value(args, (flag,))
        if value:
            out += [flag, value]
    return out


def _parse_vars_arg(raw: str | None) -> dict[str, object]:
    """The value of `--vars` as dbt reads it: a YAML mapping, of which JSON is a subset."""
    if not raw:
        return {}
    import yaml

    class TextDates(yaml.SafeLoader):
        """Leaves `2026-01-01` as text: JSON has no dates, and a model renders both the same."""

        yaml_implicit_resolvers: ClassVar[dict] = {
            first: [(tag, regexp) for tag, regexp in resolvers if tag != "tag:yaml.org,2002:timestamp"]
            for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
        }

    try:
        value = yaml.load(raw, Loader=TextDates)
    except yaml.YAMLError as exc:
        raise SystemExit(f"dbt-virtual: --vars is not valid YAML/JSON: {' '.join(str(exc).split())}") from exc
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise SystemExit("dbt-virtual: --vars must be a YAML/JSON mapping")
    return value


def _manifest_checksum(manifest: dict) -> str:
    """Checksum of the parts of a manifest that fingerprints depend on (not timestamps/invocation ids)."""
    nodes = manifest.get("nodes", {})
    parts = {
        uid: [node.get("checksum"), node.get("config"), node.get("depends_on"), node.get("columns")]
        for uid, node in sorted(nodes.items())
    }
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _inputs_hash(
    project_dir: Path,
    target: str | None,
    user_vars: dict[str, object],
    profiles_dir: str | None,
    deferral: list[str],
) -> str:
    """Hash of the dbt-virtual version and of what `dbt compile` reads: project files (path, mtime, size), target, vars, profiles, deferral
    options and their state manifests, DBT_* env."""
    h = hashlib.sha256()
    h.update(json.dumps([__version__, target, user_vars, deferral], sort_keys=True, default=str).encode("utf-8"))
    for flag, env_name in (("--state", "STATE"), ("--defer-state", "DEFER_STATE")):
        state = _option_value(deferral, (flag,)) or _dbt_option_env(env_name)
        state_manifest = project_dir / state / "manifest.json" if state else None
        if state_manifest and state_manifest.is_file():
            h.update(state_manifest.read_bytes())
    for root, dirs, files in os.walk(project_dir):
        dirs[:] = sorted(d for d in dirs if d not in _CACHE_SKIP_DIRS)
        for name in sorted(files):
            path = Path(root) / name
            try:
                st = path.stat()
            except OSError:
                continue
            h.update(f"{path.relative_to(project_dir).as_posix()}|{st.st_mtime_ns}|{st.st_size}\n".encode())
    for base in (Path(profiles_dir) if profiles_dir else project_dir, Path.home() / ".dbt"):
        profile_file = base / "profiles.yml"
        if profile_file.is_file():
            st = profile_file.stat()
            h.update(f"profiles|{profile_file}|{st.st_mtime_ns}|{st.st_size}\n".encode())
    for key in sorted(os.environ):
        if key.startswith("DBT_") and key != "DBT_VIRTUAL_FPS":
            h.update(f"{key}={os.environ[key]}\n".encode())
    return h.hexdigest()


def _compute_fingerprints(
    project_dir: Path,
    dbt_args: list[str],
    *,
    target: str | None,
    user_vars: dict[str, object],
    use_cache: bool,
) -> dict[str, str]:
    """`{model_name: fingerprint}`, from `.dbt_virtual/fingerprints.json` while valid, else a fresh compile.

    `dbt_args` carries the user's `--profiles-dir` / `--profile` / `--project-dir` and deferral options; the
    compile uses the same target and vars (so var-dependent SQL fingerprints like the real run) and no selection.
    """
    set_virtual_materializations(_virtual_materializations(project_dir, user_vars))
    out_file = project_dir / ".dbt_virtual" / "fingerprints.json"
    manifest_path = project_dir / "target" / "manifest.json"
    deferral = _deferral_args(dbt_args)
    inputs = _inputs_hash(project_dir, target, user_vars, _option_value(dbt_args, ("--profiles-dir",)), deferral)

    if use_cache and out_file.exists() and manifest_path.exists():
        try:
            cached = json.loads(out_file.read_text(encoding="utf-8"))
            meta = cached.get("cache") or {}
            if meta.get("inputs") == inputs and meta.get("manifest") == _manifest_checksum(
                json.loads(manifest_path.read_text(encoding="utf-8"))
            ):
                sys.stderr.write(f"dbt-virtual: reusing cached fingerprints ({len(cached['by_name'])} node(s))\n")
                return dict(cached["by_name"])
        except (ValueError, KeyError, OSError):
            pass

    # A model that reads its parent while compiling (`get_columns_in_relation`) needs the deferred relation.
    compile_args = ["compile", *deferral]
    if target:
        compile_args += ["--target", target]
    if user_vars:
        compile_args += ["--vars", json.dumps(user_vars)]
    for flag in ("--profiles-dir", "--profile", "--project-dir"):
        value = _option_value(dbt_args, (flag,))
        if value:
            compile_args += [flag, value]
    rc = _compile_quietly(compile_args, project_dir)
    if rc != 0:
        raise SystemExit(rc)
    manifest = _load_manifest(project_dir)
    hashed, _ = _without_interval_dates(manifest, project_dir, compile_args, user_vars)
    fps = compute_manifest_fingerprints(hashed, known_schemas=[])
    write_fingerprints_file(
        fps, out_file, cache={"inputs": inputs, "manifest": _manifest_checksum(manifest), "target": target}
    )
    sys.stderr.write(f"dbt-virtual: compiled and fingerprinted {len(fps)} node(s)\n")
    return _fps_by_name(fps)


def cmd_dbt_passthrough(project_dir_arg: str, argv: list[str]) -> int:
    """`dbt-virtual dbt [--env NAME] [--no-cache] <dbt args...>`: run dbt with `_dbt_virtual_fps` (and env).

    The fingerprints are computed in Python from a compile with the same target and vars, so physical
    names include parent fingerprints even for plain `build` / `run` / `test` / `ls`. dbt's exit code is
    returned unchanged.
    """
    env: str | None = None
    use_cache = True
    while argv and argv[0] in ("--env", "--no-cache"):
        if argv[0] == "--no-cache":
            use_cache = False
            argv = argv[1:]
        else:
            if len(argv) < 2:
                raise SystemExit("dbt-virtual dbt: --env needs a value")
            env, argv = argv[1], argv[2:]
    if argv and argv[0] == "--":
        argv = argv[1:]
    if not argv:
        raise SystemExit("usage: dbt-virtual dbt [--env NAME] [--no-cache] <dbt args...>")

    command = next((a for a in argv if a in _DBT_COMMANDS), None)
    project_dir = Path(
        _option_value(argv, ("--project-dir",)) or os.environ.get("DBT_PROJECT_DIR") or project_dir_arg
    ).resolve()
    if command is None or command in _NO_FINGERPRINT_COMMANDS or any(a in ("-h", "--help") for a in argv):
        return _run_dbt(argv, project_dir)

    if "--favor-state" in argv or (_dbt_flag_env("FAVOR_STATE") and "--no-favor-state" not in argv):
        # dbt favors the state only for unselected parents, and the fingerprint compile selects every model.
        sys.stderr.write(
            "dbt-virtual: WARNING --favor-state does not reach the fingerprint compile: a model that reads its "
            "parent's columns while compiling may be named after other SQL than it runs.\n"
        )
    target = _option_value(argv, ("--target", "-t")) or os.environ.get("DBT_TARGET")
    user_vars = _parse_vars_arg(_option_value(argv, ("--vars",)))
    by_name = _compute_fingerprints(project_dir, argv, target=target, user_vars=user_vars, use_cache=use_cache)
    merged: dict[str, object] = {**user_vars, "_dbt_virtual_fps": by_name}
    if env:
        merged["_dbt_virtual_env"] = env
        window = _build_window(argparse.Namespace(env=env, vars=json.dumps(user_vars)), project_dir)
        if window:
            merged["_dbt_virtual_window"] = _window_key(window)
    return _run_dbt([*_strip_option(argv, "--vars"), "--vars", json.dumps(merged)], project_dir)


def _passthrough_index(args: list[str]) -> int | None:
    """Index of the `dbt` subcommand when it is the one being run (after optional `--project-dir X`)."""
    i = 0
    while i < len(args):
        if args[i] == "--project-dir":
            i += 2
        elif args[i].startswith("--project-dir="):
            i += 1
        else:
            return i if args[i] == "dbt" else None
    return None


def cmd_plan(ns: argparse.Namespace) -> int:
    project_dir = Path(ns.project_dir).resolve()
    if not ns.skip_compile:
        # `--print-fps` output feeds `export DBT_VIRTUAL_FPS=$(...)`: keep dbt's output off stdout.
        rc = (_compile_quietly if ns.print_fps else _run_dbt)(_compile_args(ns), project_dir)
        if rc != 0:
            return rc

    manifest = _load_manifest(project_dir)
    manifest, dateless = _without_interval_dates(manifest, project_dir, _compile_args(ns), _user_vars(ns))
    if ns.explain_fingerprint:
        try:
            print(
                explain_fingerprint(
                    manifest,
                    ns.explain_fingerprint,
                    known_schemas=ns.known_schemas,
                    hash_compiled_ancestors=ns.hash_compiled_ancestors,
                    include_ancestors=ns.explain_ancestors,
                )
            )
        except MissingCompiledCodeError as exc:
            raise SystemExit(f"dbt-virtual: {exc}") from exc
        except ValueError as exc:
            raise SystemExit(f"dbt-virtual: {exc}") from exc
        return 0
    package_vars = _effective_package_vars(project_dir, _user_vars(ns))
    try:
        interval_vars(package_vars)
        interval_writers(package_vars)
        kinds = fill_kinds(manifest, companion_state=package_vars.get("companion_state"))
    except IntervalConfigError as exc:
        raise SystemExit(f"dbt-virtual: {exc}") from exc
    fps = _fingerprints(manifest, ns)
    out_file = project_dir / ".dbt_virtual" / "fingerprints.json"
    if ns.print_fps:
        write_fingerprints_file(fps, out_file)
        print(json.dumps(_fps_by_name(fps), separators=(",", ":"), sort_keys=True))
        return 0

    fps, actions = _plan(ns, project_dir, manifest, fps, _build_window(ns, project_dir), dateless=dateless)
    write_fingerprints_file(fps, out_file)
    # Nothing here knows which days a model that is not virtual holds, so `interval` has no effect below one.
    not_virtual = _not_virtual(manifest, fps)
    no_effect: dict[str, str] = {}
    for uid, kind in kinds.items():
        if kind == INTERVAL and (above := _ancestors(manifest, uid) & not_virtual):
            no_effect[uid] = manifest["nodes"][min(above)]["name"]

    counts: dict[str, int] = {}
    for act in actions.values():
        counts[act.action] = counts.get(act.action, 0) + 1

    plan_summary = {
        "environment": ns.env,
        "total_virtual_nodes": len(fps),
        "action_counts": counts,
        "fingerprints_file": str(out_file),
        "nodes": [
            {
                **fp.to_dict(),
                "action": actions[uid].action,
                "reason": actions[uid].reason,
                "base_fingerprint": actions[uid].base_fingerprint,
                "fill_kind": kinds.get(uid),
                "interval_no_effect_below": no_effect.get(uid),
            }
            for uid, fp in fps.items()
        ],
    }

    missing_days = []
    if interval_vars(package_vars) is not None and INTERVAL in kinds.values():
        # What the tables `--env` uses today miss; a plan must not fail because the registry cannot be read.
        report = _missing_days(project_dir, {"from_env": ns.env, "to_env": ""}, ns.target or ns.env)
        missing_days = report["missing"] if report else []
        plan_summary["missing_days"] = missing_days

    if ns.format == "json":
        print(json.dumps(plan_summary, indent=2))
    else:
        print(f"dbt-virtual plan (env={ns.env}) — {len(fps)} virtualized node(s):")
        for uid, fp in fps.items():
            act = actions[uid]
            upstreams = len(fp.upstream_fingerprints)
            print(
                f"  - [{act.action:<16}] {fp.name:<32} [{fp.materialized:<14}] "
                f"fp={fp.fingerprint} -> {fp.physical_identifier} (upstreams={upstreams})"
                + (f" fill={kinds[uid]}" if uid in kinds else "")
                + (f" (no effect: below {no_effect[uid]}, which is not virtual)" if uid in no_effect else "")
            )
        for entry in sorted(missing_days, key=lambda e: e["model"]):
            ranges = merge_ranges(entry["ranges"])
            days = ", ".join(f"{start}..{end - timedelta(days=1)}" for start, end in ranges)
            total = sum((end - start).days for start, end in ranges)
            print(f"  ! {entry['model']} misses {days} ({total} day(s)) in {ns.env}")
    return 0


def cmd_build(ns: argparse.Namespace) -> int:
    project_dir = Path(ns.project_dir).resolve()
    if not ns.skip_compile:
        rc = _run_dbt(_compile_args(ns), project_dir)
        if rc != 0:
            return rc

    manifest = _load_manifest(project_dir)
    manifest, dateless = _without_interval_dates(manifest, project_dir, _compile_args(ns), _user_vars(ns))
    fps = _fingerprints(manifest, ns)
    out_file = project_dir / ".dbt_virtual" / "fingerprints.json"
    selected: set[str] | None = None
    if ns.select or ns.exclude:
        selected = _selected_model_names(
            project_dir,
            _dbt_target(ns),
            ns.select,
            exclude=ns.exclude,
            user_vars=_user_vars(ns),
            state_args=_state_args(ns),
        )
        if selected is None:
            return 1
    window = _build_window(ns, project_dir)
    fps, actions = _plan(ns, project_dir, manifest, fps, window, selected, dateless=dateless)
    write_fingerprints_file(fps, out_file)
    models_to_build, reused_models = compute_dbt_select_for_build(actions)

    by_name = {fp.name: fp.fingerprint for fp in fps.values()}
    dbt_vars: dict[str, object] = {
        **_user_vars(ns),
        "_dbt_virtual_fps": by_name,
        "_dbt_virtual_env": ns.env,
        "_dbt_virtual_release": ns.release or "",
    }
    if window:
        dbt_vars["_dbt_virtual_window"] = _window_key(window)
    if ns.start:
        dbt_vars["_dbt_virtual_start"] = ns.start
    if ns.end:
        dbt_vars["_dbt_virtual_end"] = ns.end

    # DECISION(single_dbt_build_invocation): REUSE view sync, incremental seeding (dbt decides
    # "new table" before model pre-hooks run, so it must precede the build) and the release
    # snapshot used to be three `dbt run-operation` calls around `dbt build`, each paying a full
    # project parse. They now run in the build's own on-run-start / on-run-end hooks
    # (`dbt_virtual.run_start()`, `dbt_virtual.flush_registry(results)`), driven by these vars.
    if reused_models:
        dbt_vars["_dbt_virtual_reuse"] = reused_models
    # Its presence makes the package's hook lease and seed the selected incrementals. The hook appends every
    # model it handled (cloned, or left for dbt to build in full), so a later hook of the same invocation
    # neither leases it again nor mistakes its table for the leftover of a failed run.
    dbt_vars["_dbt_virtual_seeded"] = []
    dbt_vars["_dbt_virtual_retry"] = []  # on-run-end leaves the failed incrementals here for `dbt retry`
    if ns.release:
        # Record every current virtual node in the release, not only what dbt built, so that
        # promote/rollback of this release do not demote REUSE models and unchanged routines.
        dbt_vars["_dbt_virtual_snapshot"] = True
        dbt_vars["_dbt_virtual_failed"] = []  # on-run-end leaves what failed here for `dbt retry`

    # If the plan has nothing to build and no explicit selector overrides it, do not fall through
    # to an unscoped `dbt build` (which would build the whole project). `dbt build` of an empty
    # selection runs no hooks, so REUSE sync and the snapshot take one `run-operation` instead.
    # A user `--select` narrows the plan, it never widens it: REUSE nodes only get a view pointer,
    # whatever the selector matches. The selector was resolved with `dbt ls` above: intersect.
    if selected is not None:
        models_to_build = sorted(n for n in models_to_build if n in selected)
    if not models_to_build:
        if reused_models:
            print(f"dbt-virtual build: All {len(reused_models)} model(s) reused with zero compute.")
        else:
            print("dbt-virtual build: No planned models require a build.")
        if not reused_models and not ns.release:
            return 0
        return _run_dbt(
            [
                "run-operation",
                "virtual_finalize_plan",
                "--target",
                _dbt_target(ns),
                "--args",
                json.dumps(
                    {
                        "env": ns.env,
                        "release_id": ns.release or "",
                        "reuse": reused_models,
                        "snapshot": bool(ns.release),
                    }
                ),
                "--vars",
                json.dumps(dbt_vars),
            ],
            project_dir,
        )

    build_args = [
        "build",
        "--target",
        _dbt_target(ns),
        *_state_args(ns),
        "--vars",
        json.dumps(dbt_vars),
    ]
    # Select exactly the planned models the user's selector matched (`dbt ls` above), not the raw
    # selector: `--select tag:x` matches REUSE tables too, and building them overwrites them.
    build_args.extend(["--select", " ".join(models_to_build)])
    if ns.full_refresh:
        build_args.append("--full-refresh")
    if ns.exclude:
        # `dbt ls` above resolves models only: dbt also has to leave out the excluded tests.
        build_args.extend(["--exclude", *ns.exclude])
    if ns.indirect_selection:
        build_args.extend(["--indirect-selection", ns.indirect_selection])
    if ns.fail_fast:
        build_args.append("--fail-fast")
    return _run_build(
        build_args, project_dir, target=_dbt_target(ns), env=ns.env, dbt_vars=dbt_vars
    )


def _release_build_leases(
    target: str, project_dir: Path, *, env: str, dbt_vars: dict[str, object]
) -> None:
    """Release the table leases of a dbt call that ended without on-run-end: they would block other
    environments until they expire."""
    _run_dbt(
        [
            "run-operation", "virtual_release_build_leases", "--target", target,
            "--args", json.dumps({"env": env}), "--vars", json.dumps(dbt_vars),
        ],
        project_dir,
    )  # fmt: skip


def _run_build(
    build_args: list[str], project_dir: Path, *, target: str, env: str, dbt_vars: dict[str, object]
) -> int:
    """Run `dbt build`; release its leases when dbt stops before on-run-end. That is exit code 2: an error
    raised by a macro in on-run-start. With 1 (a failed model, or a failed SQL hook) on-run-end did run.
    `DBT_VIRTUAL_RUN_ID` names the owner of its run leases, so the release cannot touch another run's."""
    os.environ["DBT_VIRTUAL_RUN_ID"] = uuid.uuid4().hex
    try:
        rc = _run_dbt(build_args, project_dir)
        if rc == 2:
            _release_build_leases(target, project_dir, env=env, dbt_vars=dbt_vars)
        return rc
    finally:
        del os.environ["DBT_VIRTUAL_RUN_ID"]


def _selected_model_names(
    project_dir: Path,
    env: str,
    select: str | None,
    *,
    exclude: Sequence[str] = (),
    user_vars: dict[str, object] | None = None,
    state_args: Sequence[str] = (),
) -> set[str] | None:
    """Names of the models dbt's `--select` / `--exclude` match (via `dbt ls`), or None on failure."""
    args = [
        *_dbt_command(), "ls", "--quiet", "--target", env,
        "--resource-type", "model", "--output", "json", "--output-keys", "name", *state_args,
    ]  # fmt: skip
    if select:
        args.extend(["--select", select])
    if exclude:
        args.extend(["--exclude", *exclude])
    if user_vars:
        args.extend(["--vars", json.dumps(user_vars)])
    result = subprocess.run(args, cwd=project_dir, check=False, capture_output=True, text=True)
    if result.returncode != 0:
        print(result.stdout, end="")
        print(result.stderr, file=sys.stderr, end="")
        return None
    names: set[str] = set()
    for line in result.stdout.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                names.add(json.loads(line)["name"])
            except (json.JSONDecodeError, KeyError):
                continue
    return names


def cmd_run(ns: argparse.Namespace) -> int:
    """Refresh the data of the table/incremental models an environment already has, in place.

    SQLMesh `run` semantics: a model whose fingerprint is unchanged keeps its physical table
    (`<model>__<fp>`) and is re-run against it (incrementals append the new interval, tables are
    rebuilt). It uses `dbt build`, not `dbt run`, so the models' tests run right after each one and
    a failing test stops the models downstream of it from refreshing on top of bad data.
    A fingerprint that differs from the environment's registered one is a deploy and belongs to
    `build`, so `run` refuses unless `--allow-changes`.
    """
    project_dir = Path(ns.project_dir).resolve()
    if not ns.skip_compile:
        rc = _run_dbt(_compile_args(ns), project_dir)
        if rc != 0:
            return rc

    manifest = _load_manifest(project_dir)
    manifest, dateless = _without_interval_dates(manifest, project_dir, _compile_args(ns), _user_vars(ns))
    # A windowed run may only refresh tables of its own window, never a complete one the environment reuses.
    plain = fps = _fingerprints(manifest, ns)
    window = _build_window(ns, project_dir)
    keys: dict[str, tuple[str, ...]] = {}
    if window:
        keys = {
            uid: (_window_key(window),)
            for uid, fp in plain.items()
            if fp.materialized in _TABLE_TYPES and uid not in dateless
        }
        fps = _rename_nodes(manifest, plain, keys)

    if ns.state_file:
        env_state, _base, _existing, _registered = _load_state_file(ns.state_file)
    else:
        rc, state = _capture_state(
            project_dir,
            {"env": ns.env},
            target=_dbt_target(ns),
        )
        if state is None:
            return rc or 1
        env_state = dict(state.get("env_state") or {})

    selected: set[str] | None = None
    if ns.select:
        selected = _selected_model_names(
            project_dir, _dbt_target(ns), ns.select, user_vars=_user_vars(ns)
        )
        if selected is None:
            return 1
    if window:
        # `run` builds no views or routines, so a changed one counts as a parent that is left out.
        built = {uid for uid in keys if selected is None or plain[uid].name in selected}
        stale = {uid for uid, fp in fps.items() if env_state.get(fp.name) != fp.fingerprint}
        own = _built_from_other_data(manifest, plain, built, stale)
        keys.update({uid: ((ns.env,) if uid in dateless else (_window_key(window), ns.env)) for uid in own})
        fps = _rename_nodes(manifest, plain, keys)
    write_fingerprints_file(fps, project_dir / ".dbt_virtual" / "fingerprints.json")
    candidates = sorted(
        (fp for fp in fps.values() if fp.materialized in _TABLE_TYPES and (selected is None or fp.name in selected)),
        key=lambda fp: fp.name,
    )
    if not candidates:
        print("dbt-virtual run: no virtual table or incremental models to run.")
        return 0

    changed = [fp for fp in candidates if env_state.get(fp.name) != fp.fingerprint]
    if changed and not ns.allow_changes:
        print(
            f"dbt-virtual run: refusing to run; {len(changed)} model(s) differ from env "
            f"'{ns.env}' (a change is a deploy, use `dbt-virtual build`, or pass --allow-changes):",
            file=sys.stderr,
        )
        for fp in changed:
            registered = env_state.get(fp.name)
            print(
                f"  - {fp.name}: registered={registered or 'none'} current={fp.fingerprint}",
                file=sys.stderr,
            )
        return 2

    by_name = {fp.name: fp.fingerprint for fp in fps.values()}
    dbt_vars: dict[str, object] = {
        **_user_vars(ns),
        "_dbt_virtual_fps": by_name,
        "_dbt_virtual_env": ns.env,
        "_dbt_virtual_retry": [],  # as in `build`: `dbt retry` has to lease the `interval` tables again
    }
    if ns.start:
        dbt_vars["_dbt_virtual_start"] = ns.start
    if ns.end:
        dbt_vars["_dbt_virtual_end"] = ns.end

    # A changed incremental gets a new physical table: the build's own hook leases it and seeds it from the
    # base environment, as in `build`. With `--vars` or a window the hook also marks a table that is gone
    # `partial` when the run has a date window (DECISION(dates_in_vars_make_new_objects_partial)).
    seeds = any(fp.materialized == "incremental" for fp in changed) and not ns.full_refresh
    if seeds or ((_user_vars(ns) or ns.start or ns.end) and any(fp.materialized == "incremental" for fp in candidates)):
        dbt_vars["_dbt_virtual_seeded"] = []

    build_args = [
        "build",
        "--target",
        _dbt_target(ns),
        "--vars",
        json.dumps(dbt_vars),
        "--select",
        *[fp.name for fp in candidates],
    ]
    if ns.full_refresh:
        build_args.append("--full-refresh")
    return _run_build(
        build_args, project_dir, target=_dbt_target(ns), env=ns.env, dbt_vars=dbt_vars
    )


def _missing_days(project_dir: Path, op_args: dict[str, object], target: str | None) -> dict | None:
    """What `virtual_missing_days` reports; None when it failed (its output was printed)."""
    result = _run_operation(project_dir, "virtual_missing_days", op_args, target)
    for line in result.stdout.splitlines():
        if result.returncode == 0 and "DBT_VIRTUAL_MISSING_JSON:" in line:
            return json.loads(line.split("DBT_VIRTUAL_MISSING_JSON:", 1)[1].strip())
    print(result.stdout, end="")
    print(result.stderr, file=sys.stderr, end="")
    return None


def _fill_release(ns: argparse.Namespace, project_dir: Path, manifest: dict, expected: dict[str, str]) -> int:
    """`promote --fill`: completes the release in the environment that built it.

    DECISION(promote_fill_builds_in_the_releases_environment): there `ref()` reads that environment's parents, so a
    changed child is built from the new parent, and the target keeps its old version until the promotion. Parents
    first: interval days wait for partial `table` parents, and a `table` for the days of its parents, because what
    is read from an incomplete parent does not count. 0 when nothing is incomplete any more.
    """
    names = interval_vars(_package_vars(project_dir))
    if names is None:
        raise SystemExit("dbt-virtual promote --fill: needs vars.dbt_virtual.interval_vars.")
    target = ns.fill_target or ns.from_env
    op_args = {"from_env": ns.from_env, "to_env": ns.to_env, "release_id": ns.release}
    nodes = manifest["nodes"]
    above = {
        node["name"]: {nodes[parent]["name"] for parent in _ancestors(manifest, uid) if parent in nodes}
        for uid, node in nodes.items()
        if node.get("resource_type") == "model"
    }
    previous: tuple | None = None
    while True:
        report = _missing_days(project_dir, op_args, target)
        if report is None:
            return 1
        missing, partial = report["missing"], report["partial"]
        if not missing and not partial:
            return 0
        pending = {entry["model"] for entry in missing} | set(partial)
        changed = sorted(n for n in pending if n in expected and expected[n] != report["fingerprints"][n])
        if changed:
            print(
                f"dbt-virtual promote --fill: {', '.join(changed)} changed since release '{ns.release}' was built, "
                "so filling would write other code into its tables. Build a new release.",
                file=sys.stderr,
            )
            return 1
        ranges = merge_ranges([r for entry in missing for r in entry["ranges"]])
        total = sum((end - start).days for start, end in ranges)
        if previous is None:
            for start, end in ranges:
                print(
                    f"dbt-virtual promote --fill: {start}..{end - timedelta(days=1)} ({(end - start).days} day(s))"
                )
            if partial:
                print(f"dbt-virtual promote --fill: rebuild whole: {', '.join(partial)}")
            if ns.max_fill_days is not None and total > ns.max_fill_days:
                print(
                    f"dbt-virtual promote --fill: {total} day(s) to fill, more than --max-fill-days "
                    f"{ns.max_fill_days}. Nothing was built.",
                    file=sys.stderr,
                )
                return 1
            if ns.dry_run:
                return 0
        if (missing, partial) == previous:
            print("dbt-virtual promote --fill: the build did not complete the release. Stopped.", file=sys.stderr)
            return 1
        previous = (missing, partial)

        def build(
            models: list[str], *flags: str, window: dict[str, str] | None = None, fps: dict = report["fingerprints"]
        ) -> int:
            dbt_vars = {"_dbt_virtual_env": ns.from_env, "_dbt_virtual_fps": fps, **(window or {})}
            argv = ["build", "--target", target, *flags, "--select", *models, "--vars", json.dumps(dbt_vars)]
            return _run_build(argv, project_dir, target=target, env=ns.from_env, dbt_vars=dbt_vars)

        ready = [e for e in missing if not above.get(e["model"], set()) & set(partial)]
        if ready:
            for start, end in merge_ranges([r for entry in ready for r in entry["ranges"]]):
                models = sorted(
                    entry["model"]
                    for entry in ready
                    if any(date.fromisoformat(a) < end and date.fromisoformat(b) > start for a, b in entry["ranges"])
                )
                rc = build(models, window={names[0]: start.isoformat(), names[1]: end.isoformat()})
                if rc != 0:
                    return rc
        else:
            waiting = {entry["model"] for entry in missing}
            tables = [name for name in partial if not above.get(name, set()) & waiting]
            rc = build(tables, "--full-refresh")
            if rc != 0:
                return rc
            args = json.dumps({"from_env": ns.from_env, "release_id": ns.release, "models": tables})
            rc = _run_dbt(["run-operation", "virtual_mark_rebuilt", "--args", args, "--target", target], project_dir)
            if rc != 0:
                return rc


def cmd_promote(ns: argparse.Namespace) -> int:
    project_dir = Path(ns.project_dir).resolve()
    # DECISION(listed_envs_are_persistent): auditing is on by default when promoting into the base
    # environment or into one listed in `env_schemas` (prod, when the base is staging).
    if ns.audit is not None:
        audit = ns.audit
    elif ns.to_env in _listed_environments(project_dir):
        audit = True
    else:
        base_env = _base_environment(project_dir)
        if base_env is None:
            print(
                "dbt-virtual promote: WARNING could not render vars.dbt_virtual.base_environment; "
                "auditing (pass --no-audit to skip).",
                file=sys.stderr,
            )
        audit = base_env is None or ns.to_env == base_env
    op_args: dict[str, object] = {
        "from_env": ns.from_env,
        "to_env": ns.to_env,
        "release_id": ns.release,
        "audit": bool(audit),
        "max_row_drop_pct": float(ns.max_row_drop_pct),
        "lock": not ns.no_lock,
        "lock_owner": ns.lock_owner or _default_lock_owner(),
        "allow_unsealed": bool(ns.allow_unsealed),
        "require_sealed": bool(ns.require_sealed),
        "check_coverage": not ns.no_coverage_check,
        "coverage_ignore_before": ns.coverage_ignore_before or "",
        "data_diff": bool(getattr(ns, "data_diff", False)),
        "data_diff_max_mismatch_pct": getattr(ns, "max_mismatch_pct", None),
        **_source_location_args(ns.source_location),
    }
    if ns.fill and (ns.skip_fingerprint_check or ns.source_location):
        raise SystemExit("dbt-virtual promote --fill: not with --skip-fingerprint-check or --source-location.")
    if ns.dry_run and not ns.fill:
        raise SystemExit("dbt-virtual promote: --dry-run needs --fill.")
    if ns.skip_fingerprint_check:
        print(
            "dbt-virtual promote: WARNING fingerprint check skipped (--skip-fingerprint-check); a table "
            "built from other code or variables (e.g. a windowed build) can be promoted.",
            file=sys.stderr,
        )
    else:
        # The release must have been built from the code (and variables) of the target environment.
        compile_target = ns.compile_target or ns.to_env
        if not ns.skip_compile:
            rc = _run_dbt(["compile", "--target", compile_target], project_dir)
            if rc != 0:
                return rc
        manifest = _load_manifest(project_dir)
        manifest, _ = _without_interval_dates(manifest, project_dir, ["compile", "--target", compile_target], {})
        fps = compute_manifest_fingerprints(manifest, known_schemas=ns.known_schemas)
        op_args["expected_fps_json"] = json.dumps({fp.name: fp.fingerprint for fp in fps.values()})
        if ns.fill:
            rc = _fill_release(ns, project_dir, manifest, {fp.name: fp.fingerprint for fp in fps.values()})
            if rc != 0 or ns.dry_run:
                return rc
    return _run_locked_operation(
        ["run-operation", "virtual_promote", "--args", json.dumps(op_args)],
        project_dir,
        env=ns.to_env,
        op_args=op_args,
    )


def cmd_audit(ns: argparse.Namespace) -> int:
    project_dir = Path(ns.project_dir).resolve()
    op_args = {
        "from_env": ns.from_env,
        "to_env": ns.to_env,
        "release_id": ns.release or "",
        "allow_empty": bool(ns.allow_empty),
        "max_row_drop_pct": float(ns.max_row_drop_pct),
        "check_coverage": not ns.no_coverage_check,
        "coverage_ignore_before": ns.coverage_ignore_before or "",
    }
    return _run_dbt(
        ["run-operation", "virtual_audit", "--args", json.dumps(op_args)],
        project_dir,
    )


DIFF_MARKER = "DBT_VIRTUAL_DIFF_JSON:"


def _format_diff_text(summary: dict) -> str:
    lines = [f"data diff {summary.get('from_env')} -> {summary.get('to_env')}"]
    for m in summary.get("models", []):
        lines.append(
            f"  {m['model']}: {m['status']}  only_candidate={m.get('only_candidate', 0)} "
            f"only_target={m.get('only_target', 0)} changed={m.get('changed', 0)} "
            f"mismatch={m.get('mismatch_pct', 0)}%"
        )
        for col, n in (m.get("column_mismatches") or {}).items():
            if n:
                lines.append(f"      column {col}: {n} mismatches")
        for leaf in m.get("leaf_segments") or []:
            lines.append(
                f"      segment {leaf['segment']}: +{leaf['only_candidate']} -{leaf['only_target']} ~{leaf['changed']}"
            )
    lines.append("PASSED" if summary.get("passed") else f"FAILED: {', '.join(summary.get('failed_models', []))}")
    return "\n".join(lines)


def cmd_diff_data(ns: argparse.Namespace) -> int:
    """Row-level data diff (`virtual_data_diff`): checksum bisection, then a key join on small ranges."""
    project_dir = Path(ns.project_dir).resolve()
    models = None
    if ns.select:
        names = _selected_model_names(project_dir, ns.target or ns.from_env, ns.select)
        if names is None:
            return 1
        models = sorted(names)
    op_args = {
        "from_env": ns.from_env,
        "to_env": ns.to_env,
        "release_id": ns.release or "",
        "models": models,
        "threshold": ns.threshold,
        "branching": ns.branching,
        "max_depth": ns.max_depth,
        "sample_limit": ns.sample_limit,
        "exclude_columns": ns.exclude_columns or None,
        "where": ns.where or "",
        "window_days": ns.window_days,
        "max_mismatch_pct": ns.max_mismatch_pct,
    }
    result = _run_operation(project_dir, "virtual_data_diff", op_args, ns.target)
    summary = None
    for line in (result.stdout + "\n" + result.stderr).splitlines():
        if DIFF_MARKER in line:
            summary = json.loads(line.split(DIFF_MARKER, 1)[1].strip())
            break
    if summary is None:
        print(result.stdout, end="")
        print(result.stderr, file=sys.stderr, end="")
        print("dbt-virtual diff-data: dbt did not emit DBT_VIRTUAL_DIFF_JSON.", file=sys.stderr)
        return result.returncode or 1
    print(json.dumps(summary, indent=2) if ns.format == "json" else _format_diff_text(summary))
    return result.returncode


def _capture_state(
    project_dir: Path, op_args: dict[str, object], *, target: str | None = None
) -> tuple[int, dict | None]:
    """Run `virtual_export_state` and parse the `DBT_VIRTUAL_STATE_JSON:` line it logs.

    Echoes dbt's output. Returns `(returncode, state)`; `state` is None on any failure.
    """
    result = _run_operation(project_dir, "virtual_export_state", op_args, target)
    if result.stdout:
        print(result.stdout, end="" if result.stdout.endswith("\n") else "\n")
    if result.stderr:
        print(result.stderr, file=sys.stderr, end="" if result.stderr.endswith("\n") else "\n")
    if result.returncode != 0:
        return result.returncode, None

    state_marker = "DBT_VIRTUAL_STATE_JSON:"
    state_json = None
    for output in (result.stdout, result.stderr):
        for line in output.splitlines():
            if state_marker in line:
                state_json = line.split(state_marker, 1)[1].strip()
                break
        if state_json is not None:
            break
    if state_json is None:
        print(
            "dbt-virtual status: dbt completed but did not emit DBT_VIRTUAL_STATE_JSON.",
            file=sys.stderr,
        )
        return 1, None

    try:
        return 0, json.loads(state_json)
    except json.JSONDecodeError as exc:
        print(f"dbt-virtual status: invalid state JSON: {exc}", file=sys.stderr)
        return 1, None


def cmd_status(ns: argparse.Namespace) -> int:
    project_dir = Path(ns.project_dir).resolve()
    op_args = {
        "env": ns.env,
        "base_env": ns.base_env,
    }
    if not ns.output:
        return _run_dbt(
            ["run-operation", "virtual_export_state", "--args", json.dumps(op_args)],
            project_dir,
        )

    rc, state = _capture_state(project_dir, op_args)
    if state is None:
        return rc

    output_path = Path(ns.output)
    if not output_path.is_absolute():
        output_path = project_dir / output_path
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    print(f"dbt-virtual status: wrote warehouse state to {output_path}")
    return 0


def cmd_rollback(ns: argparse.Namespace) -> int:
    project_dir = Path(ns.project_dir).resolve()
    op_args = {
        "env": ns.env,
        "to_release": ns.to_release or "",
        "lock": not ns.no_lock,
        "lock_owner": ns.lock_owner or _default_lock_owner(),
    }
    return _run_locked_operation(
        ["run-operation", "virtual_rollback", "--args", json.dumps(op_args)],
        project_dir,
        env=ns.env,
        op_args=op_args,
    )


def cmd_diff(ns: argparse.Namespace) -> int:
    project_dir = Path(ns.project_dir).resolve()
    base_manifest = _load_manifest(project_dir, ns.base_manifest)
    target_manifest = _load_manifest(project_dir, ns.target_manifest)
    diffs = diff_manifests(base_manifest, target_manifest)
    has_breaking = any(d.classification == "BREAKING" for d in diffs)

    payload = {
        "has_breaking_changes": has_breaking,
        "models_changed": len(diffs),
        "diffs": [d.to_dict() for d in diffs],
    }
    if ns.format == "json":
        print(json.dumps(payload, indent=2))
    else:
        print(f"dbt-virtual diff — {len(diffs)} model(s) with schema changes:")
        for d in diffs:
            print(f"  - {d.model_name} [{d.classification}]:")
            for c in d.changes:
                print(
                    f"      {c.change_type}: {c.column} ({c.old_type or '-'} -> {c.new_type or '-'})"
                )
    if has_breaking and ns.fail_on_breaking:
        return 2
    return 0


def cmd_init_env(ns: argparse.Namespace) -> int:
    project_dir = Path(ns.project_dir).resolve()
    op_args = {
        "env": ns.env,
        "from_env": ns.from_env,
    }
    return _run_dbt(
        ["run-operation", "virtual_init_env", "--args", json.dumps(op_args)],
        project_dir,
    )


def cmd_drop_env(ns: argparse.Namespace) -> int:
    project_dir = Path(ns.project_dir).resolve()
    op_args = {
        "env": ns.env,
        **({"allow_listed": True} if ns.allow_listed else {}),
    }
    return _run_dbt(
        ["run-operation", "virtual_drop_env", "--args", json.dumps(op_args)],
        project_dir,
    )


def cmd_gc(ns: argparse.Namespace) -> int:
    project_dir = Path(ns.project_dir).resolve()
    op_args = {
        "dry_run": ns.dry_run,
        "retention_releases": ns.retention_releases,
        "retention_days": ns.retention_days,
    }
    if ns.expire_env_days is not None:
        op_args["expire_env_days"] = ns.expire_env_days
    return _run_dbt(
        ["run-operation", "virtual_gc", "--args", json.dumps(op_args)],
        project_dir,
    )


def cmd_adopt(ns: argparse.Namespace) -> int:
    project_dir = Path(ns.project_dir).resolve()
    manifest_path = project_dir / "target" / "manifest.json"
    if not ns.skip_compile or not manifest_path.exists():
        rc = _run_dbt(["compile"], project_dir)
        if rc != 0:
            return rc

    manifest = _load_manifest(project_dir)
    hashed, _ = _without_interval_dates(manifest, project_dir, ["compile"], {})
    fps = _fingerprints(hashed, ns)
    fp_map = {v.name: v.fingerprint for v in fps.values()}

    op_args = {
        "env": ns.env,
        "release_id": ns.release,
        "drop_existing_table": not ns.keep_existing_table,
    }
    # Compiled SQL of virtual views and routines: `run-operation` does not see compiled code, and
    # adopt renders their DDL templates from it.
    compiled = {
        node.get("name"): node.get("compiled_code") or node.get("compiled_sql")
        for node in (manifest.get("nodes") or {}).values()
        if node.get("resource_type") == "model"
        and is_virtual_node(node)
        and (node.get("config") or {}).get("materialized") not in ("table", "incremental")
        and (node.get("compiled_code") or node.get("compiled_sql"))
    }
    dbt_vars = {"_dbt_virtual_fps": fp_map, "_dbt_virtual_compiled": compiled}
    return _run_dbt(
        [
            "run-operation",
            "virtual_adopt",
            "--args",
            json.dumps(op_args),
            "--vars",
            json.dumps(dbt_vars),
        ],
        project_dir,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dbt-virtual",
        description="SQLMesh-style virtual data environments for dbt.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--project-dir",
        default=".",
        help="Path to dbt project directory (default: current directory).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # plan
    p_plan = sub.add_parser("plan", help="Compute Merkle-DAG fingerprints and preview environment plan.")
    p_plan.add_argument("--env", default="staging", help="Target virtual environment name.")
    p_plan.add_argument("--skip-compile", action="store_true", help="Reuse existing target/manifest.json.")
    p_plan.add_argument(
        "--hash-compiled-ancestors",
        action="store_true",
        help="Hash the compiled SQL of non-virtual ancestors too (default: raw SQL + macros, which do not depend on warehouse state).",
    )
    p_plan.add_argument(
        "--state-file",
        default=None,
        help="Optional JSON file containing warehouse env_state / base_env_state / existing_physical_tables.",
    )
    p_plan.add_argument(
        "--known-schema",
        dest="known_schemas",
        action="append",
        default=[],
        help="Known environment schema names to normalize out of SQL fingerprints.",
    )
    p_plan.add_argument("--format", choices=["text", "json"], default="text")
    p_plan.add_argument(
        "--explain-fingerprint",
        metavar="MODEL",
        default=None,
        help="Print what went into MODEL's fingerprint (normalized SQL, config, upstream fingerprints, "
        "tokens that may differ per environment) instead of the plan.",
    )
    p_plan.add_argument(
        "--explain-ancestors",
        action="store_true",
        help="With --explain-fingerprint: also print every ancestor, to find which one differs between environments.",
    )
    p_plan.add_argument(
        "--target",
        default=None,
        help="dbt profile target (default: the --env name). Lets e.g. env pr_42 build with target ci.",
    )
    p_plan.add_argument(
        "--vars",
        default=None,
        help="Extra dbt vars as a YAML or JSON mapping, merged under dbt-virtual's own vars (e.g. window vars).",
    )
    p_plan.add_argument(
        "--print-fps",
        action="store_true",
        help="Print only the compact JSON {model: fingerprint} to stdout, for "
        "`export DBT_VIRTUAL_FPS=$(dbt-virtual plan --print-fps)` before a plain `dbt run`.",
    )
    p_plan.set_defaults(func=cmd_plan)

    # dbt passthrough: handled in main() before argparse so dbt's own flags are not parsed here.
    sub.add_parser(
        "dbt",
        help="Run any dbt command with CLI fingerprints: dbt-virtual dbt [--env NAME] [--no-cache] <dbt args...>",
        add_help=False,
    )

    # build
    p_build = sub.add_parser("build", help="Seed clones, build physical tables, and sync virtual views.")
    p_build.add_argument("--env", default="staging", help="Target virtual environment name.")
    p_build.add_argument("--release", default="", help="Release identifier (e.g. v2026.10.27 or commit sha).")
    p_build.add_argument("--select", default=None, help="dbt --select expression.")
    p_build.add_argument("--start", default=None, help="Interval start. What the build creates is marked partial and cannot be promoted.")
    p_build.add_argument("--end", default=None, help="Interval end. What the build creates is marked partial and cannot be promoted.")
    p_build.add_argument("--state-file", default=None, help="Optional warehouse state JSON file for REUSE skipping.")
    p_build.add_argument("--full-refresh", action="store_true", help="Pass --full-refresh to dbt build.")
    p_build.add_argument("--skip-compile", action="store_true", help="Reuse existing target/manifest.json.")
    p_build.add_argument(
        "--hash-compiled-ancestors",
        action="store_true",
        help="Hash the compiled SQL of non-virtual ancestors too (default: raw SQL + macros, which do not depend on warehouse state).",
    )
    p_build.add_argument("--known-schema", dest="known_schemas", action="append", default=[])
    p_build.add_argument(
        "--target",
        default=None,
        help="dbt profile target (default: the --env name). Lets e.g. env pr_42 build with target ci.",
    )
    p_build.add_argument(
        "--vars",
        default=None,
        help="Extra dbt vars as a YAML or JSON mapping, merged under dbt-virtual's own vars (e.g. window vars).",
    )
    p_build.add_argument(
        "--exclude", action="append", default=[], help="dbt --exclude expression (repeatable)."
    )
    p_build.add_argument(
        "--indirect-selection",
        choices=["eager", "cautious", "buildable", "empty"],
        default=None,
        help="Pass --indirect-selection to dbt build.",
    )
    p_build.add_argument("--fail-fast", action="store_true", help="Pass --fail-fast to dbt build.")
    for p in (p_plan, p_build):
        p.add_argument(
            "--defer", action="store_true", help="Pass --defer to the dbt compile, ls and build this command runs."
        )
        p.add_argument(
            "--state",
            default=None,
            help="Pass --state <dir> to the same dbt calls as --defer, for --defer and state: selectors. "
            "A relative path starts at the project directory.",
        )
        p.add_argument(
            "--defer-state", default=None, help="Pass --defer-state <dir> to the same dbt calls as --defer."
        )
    p_build.set_defaults(func=cmd_build)

    # run
    p_run = sub.add_parser(
        "run",
        help="Refresh table/incremental models in place (same fingerprint, same physical table).",
    )
    p_run.add_argument("--env", default="prod", help="Virtual environment to refresh.")
    p_run.add_argument(
        "--base-env", default=None, help="Ignored; kept so that existing commands still parse."
    )
    p_run.add_argument(
        "--target", default=None, help="dbt profile target (default: the --env name), as on `build`."
    )
    p_run.add_argument(
        "--vars", default=None, help="Extra dbt vars as a YAML or JSON mapping; pass the ones `build` was given."
    )
    p_run.add_argument("--select", default=None, help="Only run the matching models (dbt --select expression).")
    p_run.add_argument("--start", default=None, help="Interval start, recorded in _intervals. `table` models and new tables become partial.")
    p_run.add_argument("--end", default=None, help="Interval end, recorded in _intervals. `table` models and new tables become partial.")
    p_run.add_argument("--state-file", default=None, help="Warehouse state JSON (`status --output`); default: query the warehouse.")
    p_run.add_argument(
        "--allow-changes",
        action="store_true",
        help="Run even when a model's fingerprint differs from the environment's (a deploy).",
    )
    p_run.add_argument("--full-refresh", action="store_true", help="Pass --full-refresh to dbt build.")
    p_run.add_argument("--skip-compile", action="store_true", help="Reuse existing target/manifest.json.")
    p_run.add_argument(
        "--hash-compiled-ancestors",
        action="store_true",
        help="Hash the compiled SQL of non-virtual ancestors too (default: raw SQL + macros, which do not depend on warehouse state).",
    )
    p_run.add_argument("--known-schema", dest="known_schemas", action="append", default=[])
    p_run.set_defaults(func=cmd_run)

    # promote
    p_promote = sub.add_parser("promote", help="Zero-rebuild promotion by repointing views and routines.")
    p_promote.add_argument("--from", dest="from_env", default="staging", help="Source environment.")
    p_promote.add_argument("--to", dest="to_env", default="prod", help="Target environment.")
    p_promote.add_argument("--release", required=True, help="Release ID to promote.")
    p_promote.add_argument(
        "--fill",
        action="store_true",
        help="First build the days that interval tables of the release miss, in the --from environment.",
    )
    p_promote.add_argument("--dry-run", action="store_true", help="With --fill: show the day ranges and stop.")
    p_promote.add_argument("--max-fill-days", type=int, default=None, help="With --fill: refuse to build more days.")
    p_promote.add_argument("--fill-target", default=None, help="dbt --target of the fill (default: --from).")
    p_promote.add_argument(
        "--audit",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Run the virtual_audit gate (row counts, BigQuery partition coverage) before promoting. "
        "Default: on when --to is the base environment (vars.dbt_virtual.base_environment, default prod) "
        "or is listed in vars.dbt_virtual.env_schemas.",
    )
    p_promote.add_argument(
        "--no-coverage-check",
        action="store_true",
        help="Skip the BigQuery partition coverage part of the audit.",
    )
    p_promote.add_argument(
        "--coverage-ignore-before",
        default=None,
        help="Ignore partitions older than this date (e.g. 2026-01-01) in the coverage audit "
        "(default: vars.dbt_virtual.coverage_ignore_before).",
    )
    p_promote.add_argument(
        "--skip-fingerprint-check",
        action="store_true",
        help="DANGEROUS: do not compare the release's fingerprints with the code compiled for --to. "
        "A windowed, --empty or other-branch build can then reach the target.",
    )
    p_promote.add_argument(
        "--compile-target",
        default=None,
        help="dbt --target used to compile the expected fingerprints (default: --to).",
    )
    p_promote.add_argument("--skip-compile", action="store_true", help="Reuse existing target/manifest.json.")
    p_promote.add_argument("--known-schema", dest="known_schemas", action="append", default=[])
    p_promote.add_argument(
        "--require-sealed",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Also refuse releases created before sealing existed (default). Seal one after checking it "
        "with `dbt run-operation virtual_seal_release`, or pass --no-require-sealed.",
    )
    p_promote.add_argument(
        "--allow-unsealed",
        action="store_true",
        help="DANGEROUS: promote a release whose `build --release` did not finish successfully.",
    )
    p_promote.add_argument(
        "--max-row-drop-pct",
        type=float,
        default=100.0,
        help="Maximum allowed row drop percentage when --audit is enabled.",
    )
    p_promote.add_argument(
        "--no-lock",
        action="store_true",
        help="Do not take the environment lease lock in <physical_schema>._locks.",
    )
    p_promote.add_argument(
        "--lock-owner",
        default=None,
        help="Lease owner name (default: dbt-virtual-cli:<user>@<host>).",
    )
    p_promote.add_argument(
        "--data-diff",
        action="store_true",
        help="Run the row-level virtual_data_diff against --to before promoting.",
    )
    p_promote.add_argument(
        "--max-mismatch-pct",
        type=float,
        default=None,
        help="With --data-diff: fail if more than this percentage of a model's rows differ (default: report only).",
    )
    p_promote.add_argument(
        "--source-location",
        default=None,
        metavar="DATABASE.SCHEMA",
        help="Registry and tables of the source release, e.g. the CI project (default: "
        "`physical_locations` of --from). When it differs from the location of --to, the release's "
        "tables are CLONEd into --to's location first. Run with --target of the --to environment.",
    )
    p_promote.set_defaults(func=cmd_promote)

    # audit
    p_audit = sub.add_parser("audit", help="Pre-promotion quality gate comparing candidate vs base table row counts.")
    p_audit.add_argument("--from", dest="from_env", default="staging", help="Candidate environment.")
    p_audit.add_argument("--to", dest="to_env", default="prod", help="Base environment to compare against.")
    p_audit.add_argument("--release", default="", help="Optional release ID to audit.")
    p_audit.add_argument("--allow-empty", action="store_true", help="Allow 0-row candidate tables.")
    p_audit.add_argument(
        "--max-row-drop-pct",
        type=float,
        default=100.0,
        help="Fail if row count drops by more than this percentage vs base.",
    )
    p_audit.add_argument(
        "--no-coverage-check", action="store_true", help="Skip the BigQuery partition coverage check."
    )
    p_audit.add_argument(
        "--coverage-ignore-before",
        default=None,
        help="Ignore partitions older than this date (e.g. 2026-01-01); default vars.dbt_virtual.coverage_ignore_before.",
    )
    p_audit.set_defaults(func=cmd_audit)

    # diff-data
    p_dd = sub.add_parser(
        "diff-data",
        help="Row-level data diff between two environments (checksum bisection, then key join).",
    )
    p_dd.add_argument("--from", dest="from_env", default="staging", help="Candidate environment.")
    p_dd.add_argument("--to", dest="to_env", default="prod", help="Environment to compare against.")
    p_dd.add_argument("--release", default="", help="Diff this release instead of --from.")
    p_dd.add_argument("--select", default=None, help="dbt selector limiting the models diffed.")
    p_dd.add_argument("--target", default=None, help="dbt profile target (default: dbt's default).")
    p_dd.add_argument("--max-mismatch-pct", type=float, default=None, help="Fail above this mismatch percentage per model.")
    p_dd.add_argument("--threshold", type=int, default=10000, help="Rows at or below which a range is joined, not split.")
    p_dd.add_argument("--branching", type=int, default=16, help="Sub-ranges per split.")
    p_dd.add_argument("--max-depth", type=int, default=8, help="Maximum bisection depth.")
    p_dd.add_argument("--sample-limit", type=int, default=10, help="Sample rows reported per model.")
    p_dd.add_argument("--exclude-columns", default="", help="Comma separated columns to ignore.")
    p_dd.add_argument("--where", default="", help="SQL predicate bounding both sides.")
    p_dd.add_argument("--window-days", type=int, default=None, help="Only compare the last N days of the partition column.")
    p_dd.add_argument("--format", choices=["text", "json"], default="text")
    p_dd.set_defaults(func=cmd_diff_data)

    # status
    p_status = sub.add_parser("status", help="Export live warehouse virtual environment state JSON.")
    p_status.add_argument("--env", default="staging", help="Target environment to inspect.")
    p_status.add_argument(
        "--base-env", default=None, help="Base environment to compare (default: the base_environment config)."
    )
    p_status.add_argument("--output", default=None, help="Optional path to write the exported warehouse state JSON.")
    p_status.set_defaults(func=cmd_status)

    # rollback
    p_rollback = sub.add_parser("rollback", help="Instant rollback of views and routines to a previous release.")
    p_rollback.add_argument("--env", default="prod", help="Environment to roll back.")
    p_rollback.add_argument("--to-release", default=None, help="Specific release ID (defaults to last good release).")
    p_rollback.add_argument(
        "--no-lock",
        action="store_true",
        help="Do not take the environment lease lock in <physical_schema>._locks.",
    )
    p_rollback.add_argument(
        "--lock-owner",
        default=None,
        help="Lease owner name (default: dbt-virtual-cli:<user>@<host>).",
    )
    p_rollback.set_defaults(func=cmd_rollback)

    # diff
    p_diff = sub.add_parser("diff", help="Compare column schemas across manifests and classify breaking changes.")
    p_diff.add_argument("--base-manifest", required=True, help="Path to base (e.g. prod) manifest.json.")
    p_diff.add_argument("--target-manifest", default=None, help="Path to target manifest.json (defaults to target/manifest.json).")
    p_diff.add_argument("--fail-on-breaking", action="store_true", help="Exit with code 2 if breaking column changes are detected.")
    p_diff.add_argument("--format", choices=["text", "json"], default="text")
    p_diff.set_defaults(func=cmd_diff)

    # init-env
    p_init = sub.add_parser("init-env", help="Bootstrap an ephemeral PR environment from base_environment in 0 compute.")
    p_init.add_argument("--env", required=True, help="New virtual environment name (e.g. pr_123).")
    p_init.add_argument(
        "--from",
        dest="from_env",
        default=None,
        help="Environment to point initial views at (default: the base_environment config).",
    )
    p_init.set_defaults(func=cmd_init_env)

    # drop-env
    p_drop = sub.add_parser("drop-env", help="Tear down an ephemeral virtual environment schema and registry pointers.")
    p_drop.add_argument("--env", required=True, help="Virtual environment name to drop (e.g. pr_123).")
    p_drop.add_argument(
        "--allow-listed",
        action="store_true",
        help="Drop the environment even though it is listed in env_schemas (persistent environments are refused).",
    )
    p_drop.set_defaults(func=cmd_drop_env)

    # gc
    p_gc = sub.add_parser("gc", help="Drop unreferenced physical fingerprint tables past retention.")
    p_gc.add_argument("--dry-run", action="store_true", help="Print tables to drop without dropping them.")
    p_gc.add_argument("--retention-releases", type=int, default=5)
    p_gc.add_argument("--retention-days", type=int, default=7)
    p_gc.add_argument(
        "--expire-env-days",
        type=int,
        default=None,
        help="First drop environments not in env_schemas (and not the base environment) "
        "with no registry update for N days. Default: the `expire_env_days` config (off when unset).",
    )
    p_gc.set_defaults(func=cmd_gc)

    # adopt
    p_adopt = sub.add_parser(
        "adopt",
        help="Zero-compute migration: clone existing production tables into physical_schema and convert them to virtual views.",
    )
    p_adopt.add_argument("--env", default="prod", help="Existing environment to adopt (default: prod).")
    p_adopt.add_argument("--release", default="v_adopt_initial", help="Initial baseline release ID.")
    p_adopt.add_argument(
        "--keep-existing-table",
        action="store_true",
        help="Clone into physical_schema and register in _environments without replacing the existing table with a view yet.",
    )
    p_adopt.add_argument("--skip-compile", action="store_true", help="Reuse existing target/manifest.json.")
    p_adopt.add_argument(
        "--hash-compiled-ancestors",
        action="store_true",
        help="Hash the compiled SQL of non-virtual ancestors too (default: raw SQL + macros, which do not depend on warehouse state).",
    )
    p_adopt.add_argument("--known-schema", dest="known_schemas", action="append", default=[])
    p_adopt.set_defaults(func=cmd_adopt)

    for subparser in sub.choices.values():
        if not any("--target" in action.option_strings for action in subparser._actions):
            subparser.add_argument(
                "--target",
                default=None,
                help="dbt profile target for the dbt calls (default: the profile's default target).",
            )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    idx = _passthrough_index(args)
    if idx is not None:
        project_dir = _option_value(args[:idx], ("--project-dir",)) or "."
        return cmd_dbt_passthrough(project_dir, args[idx + 1 :])
    parser = build_parser()
    ns = parser.parse_args(args)
    global _DEFAULT_TARGET
    _DEFAULT_TARGET = getattr(ns, "target", None)
    project_dir = Path(getattr(ns, "project_dir", None) or ".").resolve()
    set_virtual_materializations(_virtual_materializations(project_dir, _user_vars(ns)))
    return ns.func(ns)


if __name__ == "__main__":
    sys.exit(main())
