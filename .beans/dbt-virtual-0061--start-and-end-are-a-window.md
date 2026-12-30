---
# dbt-virtual-0061
title: '--start and --end make what a build creates partial'
status: completed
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
| Proven | CI | a cut table, view or routine is refused by `promote` or stays `partial`; the first three real-dbt tests fail on the old code (`e69173f`) | L3: `tests/test_dbt_duckdb_date_vars.py`, `test_dates_in_vars_keep_a_windowed_build_out_of_prod` on the BigQuery emulator, `tests/test_promote_guards.py` | 2026-12-29 |
| Reviewed | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive (asked for the review loop) | seven rounds, no blocking finding since the third; the last fix was tested, not reviewed again; no second person read it | the answering comment on PR #64 | 2026-12-29 |
| Shipped | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | asked to merge once the review loop converged | merge of PR #64 | 2026-12-29 |
| Verified | pending | | pending: first `--start` / `--end` build downstream, on real BigQuery | |
