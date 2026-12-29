---
# dbt-virtual-0053
title: 'Declare interval models, check the declaration, show the fill kind in plan'
status: in-progress
type: task
created_at: 2026-12-29T00:00:00Z
updated_at: 2026-12-29T00:00:00Z
---

PR 2 of `docs/specs/20261229_interval_tracking.md`. No change in behaviour for a project that declares nothing.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: Yuri Olive | make dbt-virtual state of the art against SQLMesh and dbt State | chat request, relayed by the parent session | 2026-12-29 |
| Built | Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by pending: the owner's review | fill kind per model, wrong declarations refused | branch claude/determined-curie-jvrkfp-fill-kinds | 2026-12-29 |
| Proven | CI | declarations that cannot hold are refused | L2: `tests/test_fill_kinds.py` | 2026-12-29 |
| Reviewed | pending | | pending | |
| Shipped | pending | | pending | |
| Verified | pending | | pending: first declared model downstream | |
