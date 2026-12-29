---
# dbt-virtual-0051
title: 'A build with a date in --vars registers what it creates as partial'
status: completed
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
| Built | Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by Yuri Olive (asked for the merge); review fixes by session 063ef052 | a date in vars marks created objects partial | PR #55 | 2026-12-29 |
| Proven | CI | a table built over dates in vars is refused by promote | L3: `tests/test_dbt_duckdb_date_vars.py` (real dbt-duckdb) and `test_dates_in_vars_keep_a_windowed_build_out_of_prod` (real dbt-bigquery on the emulator), in the CI of the PR's last commit | 2026-12-29 |
| Reviewed | Agent: Claude (session 063ef052), approved by Yuri Olive (asked for the review) | no second person read it | the answering comment on PR #55 | 2026-12-29 |
| Shipped | Developer: Yuri Olive | asked for the merge | merge of PR #55 | 2026-12-29 |
| Verified | pending | | pending: first downstream use | |
