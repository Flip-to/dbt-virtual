---
# dbt-virtual-0062
title: promote --fill rebuilds partial tables; plan and rollback list missing days
status: in-progress
type: task
priority: high
created_at: 2026-12-30T00:00:00Z
updated_at: 2026-12-30T00:00:00Z
---

What the first PR of `dbt-virtual-0059` left out of PR 8 of `docs/specs/20261229_interval_tracking.md`.
Checked on real BigQuery (throwaway datasets in a dev project, dropped after, 2026-12-30), with a copy of one downstream
aggregate over 10 days: built and promoted; new code built over 3 days; `promote` refused the 7 missing days;
`promote --fill` promoted a table with 12635 rows equal, by row and extracted HLL counts, to a direct query of the
source (0 rows only on either side). The model was adapted: it reads a narrowed parent and takes the window vars
instead of its own watermark macro, which reads `this` and would refuse the `interval` declaration.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: repository owner | do what PR 8 left out | chat request | 2026-12-30 |
| Built | Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by the owner | complete the release, report gaps | branch claude/determined-curie-jvrkfp-fill-rest | 2026-12-30 |
| Proven | Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by the owner | a partial table between interval tables is rebuilt in order; gaps are listed | L3: tests/test_dbt_duckdb_fill_rest.py; real BigQuery run above (2026-12-30) | 2026-12-30 |
| Reviewed | Reviewer: pending | | pending | |
| Shipped | Developer: pending | | pending | |
| Verified | Developer: pending | | pending | |
