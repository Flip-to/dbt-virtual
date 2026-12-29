---
status: accepted
kind: developer
who: "Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive"
ticket: None
spec: None
prs: [47]
---

# A deferred parent is read only from a table that a finished build registered

## Context

With `--defer`, dbt keeps a `ref()` on this project's relation as soon as that relation exists. The relation of a
virtual parent is the shared physical table `<model>__<fp>`, which exists while another environment is still filling
it, after a failed build, and after a windowed build. The environment's view may not exist, or may show an older
version (`docs/tech_debt/defer_blocked_by_other_env_table.md`).

## Decision

A parent the run does not build is read from the first of these that applies:

1. this environment's view, when its pointer names the table dbt resolved. Amended 2026-12-29: or this environment's
   table of the same date window (`docs/decisions/20261228_reuse_partial_tables_of_the_same_window.md`);
2. that shared table, when it is registered and its latest `build_quality` is not `partial`;
3. the relation the `--state` manifest names, with the same check when it is a versioned table of this registry;
4. none: the model stops with an error (`dbt compile` falls back to the environment's view instead).

The stored DDL of a view or routine does not keep that table: `promote` points it at the target environment's own view.
With `ref_resolution: physical`, which pins readers to physical tables, it keeps the relation it was built on.

## Why

The model built on the parent is itself shared through its fingerprint, so data read from an unfinished or outdated
parent would reach other environments as a complete table.

## Alternatives

- Always read the `--state` relation, like dbt's `--favor-state`: ignores a current version that is already built.
- Always read the environment's view: it does not exist in a fresh PR environment, and can be outdated.
- Sync a view for every deferred parent before the run: creates objects the user did not select.

## Impact

- Two registry queries per dbt call that uses `--defer`, kept in `graph` for the run.
- A release does not contain a deferred parent, so `promote` needs the target to have it already
  (`docs/tech_debt/promote_does_not_check_deferred_parents.md`).
- `dbt retry` does not defer this way: dbt gives its hooks and models an empty selection.
- Revisit if dbt lets a package decide whether a relation counts as existing.

## Who

Yuri Olive approved fixing the ranked gaps of the review in chat, 2026-12-28. The design is by Claude (session
063ef052-160e-4993-bb03-b089ee12c219) and is open to review in the PR.
