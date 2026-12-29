---
# dbt-virtual-0049
title: 'Spec: interval tracking, promotion fills only the missing days'
status: completed
type: task
created_at: 2026-12-29T00:00:00Z
updated_at: 2026-12-29T00:00:00Z
---

Spec only: `docs/specs/20261229_interval_tracking.md`. The owner accepted the
spec and its three proposed choices on 2026-12-29; each has a file in `docs/decisions/20261229_*.md`. Each implementation
PR gets its own bean.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: Yuri Olive | a step-by-step replacement for SQLMesh | chat request, relayed by the parent session | 2026-12-29 |
| Built | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | days per table, declared per model; dates out of the fingerprint only after promote checks days | PR #52; spec accepted by the owner (chat, relayed by the parent session) | 2026-12-29 |
| Proven | n/a: a spec has no behavior to prove | the gap it starts from was reproduced on real dbt-duckdb (3 of 10 days promoted) | probe of 2026-12-29, table in the spec's Problem | 2026-12-29 |
| Reviewed | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | the author's own review, 5 rounds until no blocking finding: no second person reviewed the design | https://github.com/Flip-to/dbt-virtual/pull/52#issuecomment-8189373056 | 2026-12-29 |
| Shipped | Developer: Yuri Olive | approved the merge once CI passes (chat, relayed by the parent session) | merge of Flip-to/dbt-virtual#52 | 2026-12-29 |
| Verified | n/a: no code | | each implementation PR has its own | |
