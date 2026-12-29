---
status: accepted
kind: developer
who: "Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by the owner (answered in the parent session on 2026-12-29, relayed to this one)"
ticket: None
prs: [53]
---

# A virtual incremental model also hashes the macros it calls

## Context

A virtual node hashes its compiled and raw SQL. `dbt compile` renders `is_incremental()` as False for a table that
does not exist yet, so a macro called only from that branch appears in neither: the raw SQL holds the call, not the
macro's body. Reproduced on real dbt-duckdb, 2026-12-29: changing the filter inside such a macro left the fingerprint
unchanged (`tests/test_dbt_duckdb_macro_changes.py`), so `plan` said `REUSE` for a model whose logic had changed.

## Decision

A virtual `incremental` model also hashes `macro_closure_hash` of its raw SQL: the macros it calls, transitively,
except dbt's, the adapters' and dbt-virtual's own. The macros called by its pre- and post-hooks and a project's
`get_incremental_<strategy>_sql` count too. The key is added only when there is such a macro.

## Why

It is the rule non-virtual ancestors already follow (`macro_closure_hash`). SQLMesh hashes a model's macro
definitions too (`sqlmesh/core/model/definition.py`, commit `628e3b2`).

## Alternatives

- Compile twice, once as incremental. dbt has no switch for it, and the branch needs a real table.
- Hash only the macros called inside `is_incremental()` blocks. Finding the blocks means parsing Jinja, and a miss
  is silent.
- Hash macros for every virtual node. A table's compiled SQL already shows what the macros in
  its SQL render.

## Impact

- Once, on upgrade: every virtual incremental model that calls a project or package macro, and everything below it,
  gets a new fingerprint. Incrementals are seeded by clone from the base environment; tables below them are built.
  A release made by an older version is refused by `promote`'s fingerprint check: build it again.
- Editing a comment in such a macro, or upgrading a package that holds one, rebuilds those models.
- Still not seen: a change inside an `is_incremental()` branch that depends only on a `var()` value; and, for a
  virtual `table`, a macro that its hooks call or that runs without printing SQL (`{% do run_query(...) %}`); and a
  project's override of a macro that only dbt's own strategies call, such as `default__get_merge_sql`.
- `dbt-virtual dbt` keys its cached fingerprints by the package version too, so an upgrade recomputes them.

## Who

Developer decision by the agent (session 01JdL4wNRVUN2WxXaioqombc) while working on the request to compare
dbt-virtual with SQLMesh and dbt State. The owner accepted the one-time fingerprint change on 2026-12-29:
asked in the parent session "Você aceita essa mudança de fingerprint do #53?", they answered "sim".
This session received that answer relayed by the parent session. The PR review is still pending.
