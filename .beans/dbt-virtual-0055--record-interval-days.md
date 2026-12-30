---
# dbt-virtual-0055
title: Record which days each interval table holds
status: completed
type: task
priority: high
created_at: 2026-12-29T00:00:00Z
updated_at: 2026-12-30T00:00:00Z
---

PR 4 of `docs/specs/20261229_interval_tracking.md`.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: repository owner | finish the interval tracking spec, stacked | chat request | 2026-12-29 |
| Built | Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by the owner | days removed before a run, added after it; the review findings fixed by session 063ef052 | https://github.com/Flip-to/dbt-virtual/pull/59 | 2026-12-30 |
| Proven | CI | the recorded days are the whole days each run wrote and its parents held; a run that fails or stops leaves days missing, never too many | L3: `tests/test_dbt_duckdb_record_days.py` (real dbt-duckdb) and `test_interval_days_are_recorded_and_inherited` (real dbt-bigquery on the emulator); L1: `tests/test_interval_days.py`; CI run 52851551842 on `630de5e` | 2026-12-30 |
| Reviewed | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive (asked for the review loop) | six rounds, no blocking finding in the last; its fixes were tested, not reviewed again; no second person read it | the answering comment on PR #59 | 2026-12-30 |
| Shipped | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | asked to merge once the review loop converged | merge of PR #59 | 2026-12-30 |
| Verified | pending | | pending: first run with `interval_vars` on real BigQuery | |
