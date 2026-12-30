---
# dbt-virtual-0061
title: '--start and --end make what a build creates partial'
status: in-progress
type: task
created_at: 2026-12-29T00:00:00Z
updated_at: 2026-12-29T00:00:00Z
---

Closes the question PR 55 left open in `docs/decisions/20261229_dates_in_vars_make_new_objects_partial.md`: a table built
with `dbt-virtual build --start` was registered as `full` and could be promoted with a few days in it.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: Yuri Olive | count `--start` / `--end` as a date window | chat answer to the question of PR #55 | 2026-12-29 |
| Built | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | the existing date window rule also reads the two CLI options | PR #64 | 2026-12-29 |
| Proven | pending | | | |
| Reviewed | pending | | | |
| Shipped | pending | | | |
| Verified | pending | | | |
