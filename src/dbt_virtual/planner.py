"""Plan classification, warehouse state diffing, and schema compatibility checks for dbt-virtual.

Replicates SQLMesh's core plan/diff engine on top of dbt manifests and warehouse state:
1. Classifies every virtualized node into:
   - `REUSE`            — identical fingerprint already active or present in `<physical_schema>` (0 compute)
   - `SEED_INCREMENTAL` — new fingerprint for an incremental model with a `prod` base table to `CLONE`
   - `FULL_BUILD`       — new table model or incremental model with no base table
   - `ROUTINE_DEPLOY`   — new/modified UDF, TVF, or stored procedure
   - `VIEW_DEPLOY`      — new/modified `view` model (no physical table; REUSE when unchanged)
2. Performs column-level schema compatibility analysis (`NON_BREAKING` vs `BREAKING`) between
   environments or manifest versions to warn before promotion.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from dbt_virtual.fingerprint import (
    ROUTINE_MATERIALIZATIONS,
    NodeFingerprint,
    extract_sql_output_columns,
)

ROUTINE_TYPES = set(ROUTINE_MATERIALIZATIONS)
VIEW_TYPES = {"view"}


@dataclass(frozen=True)
class NodePlanAction:
    """Planned execution action for a single virtualized node."""

    unique_id: str
    name: str
    resource_type: str
    materialized: str
    fingerprint: str
    physical_identifier: str
    action: str  # REUSE | SEED_INCREMENTAL | FULL_BUILD | ROUTINE_DEPLOY | VIEW_DEPLOY
    reason: str
    base_fingerprint: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "unique_id": self.unique_id,
            "name": self.name,
            "resource_type": self.resource_type,
            "materialized": self.materialized,
            "fingerprint": self.fingerprint,
            "physical_identifier": self.physical_identifier,
            "action": self.action,
            "reason": self.reason,
            "base_fingerprint": self.base_fingerprint,
        }


COMPATIBLE_TYPE_WIDENINGS: dict[str, set[str]] = {
    "INT64": {"NUMERIC", "BIGNUMERIC", "FLOAT64", "DECIMAL", "BIGDECIMAL"},
    "INTEGER": {"BIGINT", "NUMERIC", "DOUBLE", "FLOAT", "DECIMAL", "NUMBER"},
    "INT": {"BIGINT", "INT64", "NUMERIC", "FLOAT64", "DOUBLE"},
    "NUMERIC": {"BIGNUMERIC", "FLOAT64"},
    "DECIMAL": {"BIGDECIMAL", "FLOAT64", "DOUBLE"},
    "DATE": {"DATETIME", "TIMESTAMP"},
}

TYPE_SYNONYMS: dict[str, str] = {
    "INT": "INT64",
    "SMALLINT": "INT64",
    "BYTEINT": "INT64",
    "DECIMAL": "NUMERIC",
    "BIGDECIMAL": "BIGNUMERIC",
    "FLOAT": "FLOAT64",
    "DOUBLE": "FLOAT64",
    "BOOL": "BOOLEAN",
    "TEXT": "VARCHAR",
}


def is_compatible_type_widening(old_type: str, new_type: str) -> bool:
    """Return True if `old_type -> new_type` is an equivalent synonym or lossless widening (like SQLMesh BigQuery SCHEMA_DIFFER_KWARGS)."""
    o = (old_type or "").upper().strip()
    n = (new_type or "").upper().strip()
    if not o or not n or o == n:
        return True
    o_canon = TYPE_SYNONYMS.get(o, o)
    n_canon = TYPE_SYNONYMS.get(n, n)
    if o_canon == n_canon:
        return True
    # Parameterized STRING(n) -> STRING or VARCHAR(n) -> VARCHAR
    if o.startswith("STRING(") and n == "STRING":
        return True
    if o.startswith("BYTES(") and n == "BYTES":
        return True
    if o.startswith("VARCHAR(") and n in {"VARCHAR", "TEXT", "STRING"}:
        return True
    allowed = COMPATIBLE_TYPE_WIDENINGS.get(o, set()) | COMPATIBLE_TYPE_WIDENINGS.get(o_canon, set())
    return n in allowed or n_canon in allowed


@dataclass(frozen=True)
class ColumnChange:
    """A single column addition, removal, or type change on a model."""

    column: str
    change_type: str  # ADDED | DROPPED | TYPE_WIDENED | TYPE_CHANGED
    old_type: str | None = None
    new_type: str | None = None

    @property
    def is_breaking(self) -> bool:
        return self.change_type in {"DROPPED", "TYPE_CHANGED"}

    def to_dict(self) -> dict[str, Any]:
        return {
            "column": self.column,
            "change_type": self.change_type,
            "old_type": self.old_type,
            "new_type": self.new_type,
            "is_breaking": self.is_breaking,
        }


@dataclass(frozen=True)
class ModelSchemaDiff:
    """Schema compatibility report for a single model between two environments/states."""

    model_name: str
    changes: list[ColumnChange] = field(default_factory=list)
    removed: bool = False

    @property
    def classification(self) -> str:
        if self.removed:
            return "BREAKING"
        if not self.changes:
            return "IDENTICAL"
        if any(c.is_breaking for c in self.changes):
            return "BREAKING"
        return "NON_BREAKING"

    def to_dict(self) -> dict[str, Any]:
        return {
            "model_name": self.model_name,
            "classification": self.classification,
            "removed": self.removed,
            "changes": [c.to_dict() for c in self.changes],
        }


def classify_plan_actions(
    fingerprints: dict[str, NodeFingerprint],
    *,
    env_state: dict[str, str] | None = None,
    base_env_state: dict[str, str] | None = None,
    existing_physical_tables: set[str] | None = None,
    full_refresh: bool = False,
    registered_physical_tables: set[str] | None = None,
    partial_physical_tables: set[str] | None = None,
    base_physical_tables: set[str] | None = None,
    partial_objects: set[str] | None = None,
) -> dict[str, NodePlanAction]:
    """Classify each virtualized node into REUSE, SEED_INCREMENTAL, FULL_BUILD, or ROUTINE_DEPLOY.

    Parameters
    ----------
    fingerprints:
        Mapping of `unique_id -> NodeFingerprint` from `compute_manifest_fingerprints`.
    env_state:
        Optional mapping of `model_name -> active_fingerprint` in the target environment (`_environments`).
    base_env_state:
        Optional mapping of `model_name -> active_fingerprint` in `base_environment` (`prod`).
    existing_physical_tables:
        Optional set of physical table names (`<model>__<fp>`) already materialized in `<physical_schema>`.
    full_refresh:
        When True, forces `FULL_BUILD` on all table/incremental models.
    registered_physical_tables:
        Optional set of physical tables referenced by `_environments` or `_releases`, i.e. written
        by a build that finished. When given, an existing table that is not registered (e.g. a
        clone whose `dbt build` failed) is rebuilt instead of reused.
    base_physical_tables:
        Physical tables in the base environment's location when it differs from the target's
        (`physical_locations`, cross-project). They can seed an incremental model by clone but are
        never reused in place.
    partial_physical_tables:
        Physical tables whose latest registration is a windowed or `--empty` build
        (`build_quality = 'partial'`). They are neither reused nor cloned as an incremental
        seed: another environment would inherit the missing data. The caller leaves out the ones that
        hold exactly the date window of this build.
    partial_objects:
        Views and routines of the target environment built over a window, deployed again although their
        fingerprint did not change. The caller passes none for a build with a window.
    """
    env_map = env_state or {}
    base_map = base_env_state or {}
    phys_tables = set(existing_physical_tables or set())
    if registered_physical_tables is not None:
        phys_tables &= set(registered_physical_tables)

    # Without a catalog snapshot, treat state pointers as evidence that physical tables exist.
    # When a snapshot is supplied, it is authoritative and can reveal stale registry pointers.
    if existing_physical_tables is None:
        for model_name, fp in (*env_map.items(), *base_map.items()):
            phys_tables.add(f"{model_name}__{fp}")
    if partial_physical_tables:
        phys_tables -= set(partial_physical_tables)

    seed_tables = phys_tables | (set(base_physical_tables or set()) - set(partial_physical_tables or set()))

    actions: dict[str, NodePlanAction] = {}
    for uid, fp_obj in sorted(fingerprints.items()):
        base_fp = base_map.get(fp_obj.name) or env_map.get(fp_obj.name)
        mat = fp_obj.materialized

        active = env_map.get(fp_obj.name) == fp_obj.fingerprint
        partial = active and fp_obj.name in (partial_objects or ())
        if mat in VIEW_TYPES:
            # A view has no physical table: it is registered with a DDL template, like a routine.
            if active and not full_refresh and not partial:
                action = "REUSE"
                reason = "View fingerprint already active in target environment"
            else:
                action = "VIEW_DEPLOY"
                reason = "View SQL or upstream changed" if base_fp else "New virtualized view"
                if partial:
                    reason = "View built over a date window; deployed again without one"
        elif mat in ROUTINE_TYPES:
            if active and not full_refresh and not partial:
                action = "REUSE"
                reason = "Routine fingerprint already active in target environment"
            else:
                action = "ROUTINE_DEPLOY"
                reason = (
                    "Routine SQL or upstream signature changed"
                    if base_fp
                    else "New virtualized routine"
                )
                if partial:
                    reason = "Routine built over a date window; deployed again without one"
        elif not full_refresh and fp_obj.physical_identifier in phys_tables:
            action = "REUSE"
            reason = f"Physical table {fp_obj.physical_identifier} already exists in warehouse (0 compute)"
        elif (
            not full_refresh
            and mat == "incremental"
            and fp_obj.name in base_map
            and f"{fp_obj.name}__{base_map[fp_obj.name]}" in seed_tables
        ):
            action = "SEED_INCREMENTAL"
            reason = (
                f"Zero-copy CLONE from base fingerprint {base_map[fp_obj.name]} + incremental delta"
            )
        else:
            action = "FULL_BUILD"
            reason = (
                "Full refresh requested"
                if full_refresh
                else f"Build physical table {fp_obj.physical_identifier}"
            )

        actions[uid] = NodePlanAction(
            unique_id=uid,
            name=fp_obj.name,
            resource_type=fp_obj.resource_type,
            materialized=mat,
            fingerprint=fp_obj.fingerprint,
            physical_identifier=fp_obj.physical_identifier,
            action=action,
            reason=reason,
            base_fingerprint=base_fp,
        )

    return actions


def compute_dbt_select_for_build(actions: dict[str, NodePlanAction]) -> tuple[list[str], dict[str, str]]:
    """Split planned actions into:
    1. `models_to_build`: model names requiring `dbt build` (`SEED_INCREMENTAL`, `FULL_BUILD`, `ROUTINE_DEPLOY`, `VIEW_DEPLOY`)
    2. `reused_models`: mapping of `model_name -> fingerprint` for `REUSE` table/incremental models
       that only need a zero-compute view pointer sync.
    """
    models_to_build: list[str] = []
    reused_models: dict[str, str] = {}

    for act in actions.values():
        if act.action == "REUSE":
            if act.materialized in {"table", "incremental"}:
                reused_models[act.name] = act.fingerprint
        else:
            models_to_build.append(act.name)

    return sorted(models_to_build), reused_models


def diff_model_columns(
    model_name: str,
    old_columns: dict[str, str],
    new_columns: dict[str, str],
) -> ModelSchemaDiff:
    """Compare column `name -> data_type` mappings and classify BREAKING vs NON_BREAKING changes."""
    norm_old = {k.lower(): (k, (v or "").upper().strip()) for k, v in old_columns.items()}
    norm_new = {k.lower(): (k, (v or "").upper().strip()) for k, v in new_columns.items()}

    changes: list[ColumnChange] = []

    for col_key, (orig_name, old_type) in sorted(norm_old.items()):
        if col_key not in norm_new:
            changes.append(ColumnChange(column=orig_name, change_type="DROPPED", old_type=old_type))
        else:
            _, new_type = norm_new[col_key]
            if old_type and new_type and old_type != new_type:
                if is_compatible_type_widening(old_type, new_type):
                    if TYPE_SYNONYMS.get(old_type, old_type) != TYPE_SYNONYMS.get(new_type, new_type):
                        changes.append(
                            ColumnChange(
                                column=orig_name,
                                change_type="TYPE_WIDENED",
                                old_type=old_type,
                                new_type=new_type,
                            )
                        )
                else:
                    changes.append(
                        ColumnChange(
                            column=orig_name,
                            change_type="TYPE_CHANGED",
                            old_type=old_type,
                            new_type=new_type,
                        )
                    )

    for col_key, (orig_name, new_type) in sorted(norm_new.items()):
        if col_key not in norm_old:
            changes.append(ColumnChange(column=orig_name, change_type="ADDED", new_type=new_type))

    return ModelSchemaDiff(model_name=model_name, changes=changes)


def diff_manifests(
    old_manifest: dict[str, Any],
    new_manifest: dict[str, Any],
    *,
    dialect: str = "bigquery",
) -> list[ModelSchemaDiff]:
    """Compare declared or SQL-AST-projected column schemas across two dbt `manifest.json` payloads."""
    old_nodes = old_manifest.get("nodes") or {}
    new_nodes = new_manifest.get("nodes") or {}

    def _extract_cols(node: dict[str, Any]) -> dict[str, str]:
        compiled = node.get("compiled_code") or node.get("compiled_sql") or ""
        inferred = extract_sql_output_columns(compiled, dialect=dialect)
        declared = {
            col_name: (col_meta.get("data_type") or "")
            for col_name, col_meta in (node.get("columns") or {}).items()
        }
        if not inferred:
            return declared
        # Compiled projections determine which columns exist; declared metadata may
        # be partial, but provides types when available.
        declared_types = {name.lower(): data_type for name, data_type in declared.items()}
        return {
            name: declared_types.get(name.lower(), inferred_type)
            for name, inferred_type in inferred.items()
        }

    diffs: list[ModelSchemaDiff] = []
    for uid, old_node in sorted(old_nodes.items()):
        if uid not in new_nodes and old_node.get("resource_type") == "model":
            diffs.append(ModelSchemaDiff(model_name=old_node.get("name", uid), removed=True))

    for uid, new_node in sorted(new_nodes.items()):
        if uid not in old_nodes:
            continue
        old_node = old_nodes[uid]
        old_cols = _extract_cols(old_node)
        new_cols = _extract_cols(new_node)
        if old_cols or new_cols:
            diff = diff_model_columns(new_node.get("name", uid), old_cols, new_cols)
            if diff.changes:
                diffs.append(diff)
    return diffs
