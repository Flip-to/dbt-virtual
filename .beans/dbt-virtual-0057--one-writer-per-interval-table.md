---
# dbt-virtual-0057
title: One writer per tracked interval table
status: in-progress
type: task
priority: high
created_at: 2026-12-29T00:00:00Z
updated_at: 2026-12-29T00:00:00Z
---

PR 6 of `docs/specs/20261229_interval_tracking.md`. Limitation: `dbt-virtual run` in a lower environment stops at
a table that production uses instead of skipping it.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: repository owner | finish the interval tracking spec, stacked | chat request | 2026-12-29 |
| Built | Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by the owner | a PR must not change the table production uses | branch claude/determined-curie-jvrkfp-writers | 2026-12-29 |
| Proven | Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by the owner | refused runs write nothing | L3: tests/test_dbt_duckdb_table_writers.py, 2 passed, 2 failed without the macro change (2026-12-29) | 2026-12-29 |
| Reviewed | Reviewer: pending | | pending | |
| Shipped | Developer: pending | | pending | |
| Verified | Developer: pending | | pending | |
