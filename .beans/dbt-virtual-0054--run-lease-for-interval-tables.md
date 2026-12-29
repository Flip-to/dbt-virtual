---
# dbt-virtual-0054
title: 'One writer per interval table: a lease per run'
status: completed
type: task
created_at: 2026-12-29T00:00:00Z
updated_at: 2026-12-29T00:00:00Z
---

PR 3 of `docs/specs/20261229_interval_tracking.md`. Only models that declare `interval` are affected.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: Yuri Olive | make dbt-virtual state of the art against SQLMesh and dbt State | chat request, relayed by the parent session | 2026-12-29 |
| Built | Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by Yuri Olive (asked for the merge); review fixes by session 063ef052 | run lease and model check | PR #58 | 2026-12-29 |
| Proven | CI | a second writer stops before it writes | L3: `tests/test_dbt_duckdb_run_leases.py`, and `test_an_interval_table_has_one_writer` on the BigQuery emulator | 2026-12-29 |
| Reviewed | Agent: Claude (session 063ef052), approved by Yuri Olive (asked for the review) | no second person read it | the answering comment on PR #58 | 2026-12-29 |
| Shipped | Developer: Yuri Olive | asked for the merge | merge of PR #58 | 2026-12-29 |
| Verified | pending | | pending: first declared model downstream | |
