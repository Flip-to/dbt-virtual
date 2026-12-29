---
# dbt-virtual-0048
title: 'PR environments with the same date window share partial tables'
status: in-progress
type: task
created_at: 2026-12-28T00:00:00Z
updated_at: 2026-12-28T00:00:00Z
---

First of two steps agreed for `docs/tech_debt/window_vars_change_fingerprints.md`. Decision:
`docs/decisions/20261228_reuse_partial_tables_of_the_same_window.md`. Pays
`docs/tech_debt/reuse_pointer_build_quality.md`. The second step (models the window does not affect) waits for a
measurement.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: Yuri Olive | CI over a date window rebuilt every table on each push | chat request: reuse the same window | 2026-12-28 |
| Built | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | the window is part of the table name in PR environments (a first version that recorded it in the registry was dropped in review) | Flip-to/dbt-virtual#51 | 2026-12-28 |
| Proven | CI | L3: test_pull_requests_with_the_same_window_share_tables_that_stay_partial on real dbt-bigquery (emulator) | pending: CI run | |
| Reviewed | pending | | pending | |
| Shipped | pending | | pending | |
| Verified | pending | | pending: first downstream use of a release with this change | |
