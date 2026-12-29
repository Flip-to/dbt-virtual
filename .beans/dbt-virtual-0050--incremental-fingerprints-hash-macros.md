---
# dbt-virtual-0050
title: 'A macro change in an is_incremental() branch changes the fingerprint'
status: completed
type: bug
created_at: 2026-12-29T00:00:00Z
updated_at: 2026-12-29T00:00:00Z
---

Found while comparing with SQLMesh. Decision:
`docs/decisions/20261229_incremental_fingerprints_hash_macros.md`.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: Yuri Olive | make dbt-virtual state of the art against SQLMesh and dbt State | chat request, relayed by the parent session | 2026-12-29 |
| Built | Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by the owner for the fingerprint change (2026-12-29, relayed by the parent session) | incrementals hash their macro closure, their hooks' macros and a custom strategy's macro | Flip-to/dbt-virtual#53 | 2026-12-29 |
| Proven | CI | a changed macro gives the incremental model a new fingerprint | L3: `tests/test_dbt_duckdb_macro_changes.py` (real dbt-duckdb) and `test_incremental_fingerprint_follows_a_dispatched_macro_of_the_incremental_branch` (BigQuery emulator); `tests/test_fingerprint.py` for hooks, strategies and dispatch | 2026-12-29 |
| Reviewed | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | review rounds until no blocking finding; no second person read it | the answering comment on Flip-to/dbt-virtual#53 | 2026-12-29 |
| Shipped | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | asked to merge once the review loop converged | merge of Flip-to/dbt-virtual#53 | 2026-12-29 |
| Verified | pending | | pending: first downstream use | |
