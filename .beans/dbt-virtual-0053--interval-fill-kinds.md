---
# dbt-virtual-0053
title: 'Declare interval models, check the declaration, show the fill kind in plan'
status: completed
type: task
created_at: 2026-12-29T00:00:00Z
updated_at: 2026-12-29T00:00:00Z
---

PR 2 of `docs/specs/20261229_interval_tracking.md`. No change in behaviour for a project that declares nothing.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: Yuri Olive | make dbt-virtual state of the art against SQLMesh and dbt State | chat request, relayed by the parent session | 2026-12-29 |
| Built | Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by Yuri Olive (asked for the merge); review fixes by session 063ef052 | fill kind per model, wrong declarations refused | PR #56 | 2026-12-29 |
| Proven | CI | declarations that cannot hold are refused | L3: `tests/test_dbt_duckdb_fill_kinds.py` and `test_plan_checks_an_interval_declaration_of_a_partitioned_model` (emulator); L2: `tests/test_fill_kinds.py` | 2026-12-29 |
| Reviewed | Agent: Claude (session 063ef052), approved by Yuri Olive (asked for the review) | no second person read it | the answering comment on PR #56 | 2026-12-29 |
| Shipped | Developer: Yuri Olive | asked for the merge | merge of PR #56 | 2026-12-29 |
| Verified | pending | | pending: first declared model downstream | |
