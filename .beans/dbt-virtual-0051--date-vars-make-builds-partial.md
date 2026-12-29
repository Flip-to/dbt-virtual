---
# dbt-virtual-0051
title: 'A build with a date in --vars registers what it creates as partial'
status: in-progress
type: task
created_at: 2026-12-29T00:00:00Z
updated_at: 2026-12-29T00:00:00Z
---

PR 1 of `docs/specs/20261229_interval_tracking.md`. Decision:
`docs/decisions/20261229_dates_in_vars_make_new_objects_partial.md`.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: Yuri Olive | make dbt-virtual state of the art against SQLMesh and dbt State | chat request, relayed by the parent session | 2026-12-29 |
| Built | Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by pending: the owner's review | a date in vars marks created objects partial | branch claude/determined-curie-jvrkfp-date-vars-partial | 2026-12-29 |
| Proven | CI | a table built over dates in vars is refused by promote | L3: `tests/test_dbt_duckdb_date_vars.py` (real dbt-duckdb), 3 tests fail without the change | 2026-12-29 |
| Reviewed | pending | | pending | |
| Shipped | pending | | pending | |
| Verified | pending | | pending: first downstream use | |
