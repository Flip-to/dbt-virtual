---
# dbt-virtual-0050
title: 'A macro change in an is_incremental() branch changes the fingerprint'
status: in-progress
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
| Built | Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by the owner for the fingerprint change (2026-12-29, relayed by the parent session); PR review pending | incrementals hash their macro closure | branch claude/determined-curie-jvrkfp-macro-hash | 2026-12-29 |
| Proven | CI | a changed macro gives the incremental model a new fingerprint | L3: `tests/test_dbt_duckdb_macro_changes.py` (real dbt-duckdb), fails without the fix | 2026-12-29 |
| Reviewed | pending | | pending | |
| Shipped | pending | | pending | |
| Verified | pending | | pending: first downstream use | |
