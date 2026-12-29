---
# dbt-virtual-0049
title: 'Spec: interval tracking, promotion fills only the missing days'
status: in-progress
type: task
created_at: 2026-12-29T00:00:00Z
updated_at: 2026-12-29T00:00:00Z
---

Spec only: `docs/specs/20261229_interval_tracking.md`. Three choices wait for the owner, marked **[open]** there: what to do
with history copied from production, whether `promote` fills or refuses by default, and whether to try dbt State in CI. Each implementation PR gets its
own bean.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: Yuri Olive | a step-by-step replacement for SQLMesh | chat request, relayed by the parent session | 2026-12-29 |
| Built | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | days per table, declared per model; dates out of the fingerprint only after promote checks days | PR #52 (draft); approval of the spec is pending | |
| Proven | n/a: a spec has no behavior to prove | the gap it starts from was reproduced on real dbt-duckdb (3 of 10 days promoted) | probe of 2026-12-29, table in the spec's Problem | 2026-12-29 |
| Reviewed | pending | | pending | |
| Shipped | pending | | pending | |
| Verified | n/a: no code | | each implementation PR has its own | |
