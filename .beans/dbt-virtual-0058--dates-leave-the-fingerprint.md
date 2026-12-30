---
# dbt-virtual-0058
title: The dates leave the fingerprint of interval models
status: in-progress
type: task
priority: high
created_at: 2026-12-29T00:00:00Z
updated_at: 2026-12-29T00:00:00Z
---

PR 7 of `docs/specs/20261229_interval_tracking.md`. Not verified: a BigQuery project whose `is_incremental()`
block is true at compile time (the spec's open question; the DuckDB test compiles the same SQL before and after).

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: repository owner | finish the interval tracking spec, stacked | chat request | 2026-12-29 |
| Built | Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by the owner | one table per code so days add up | branch claude/determined-curie-jvrkfp-fp-dates | 2026-12-29 |
| Proven | Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by the owner | two windows, one table with the days of both | L3: tests/test_dbt_duckdb_dateless_fingerprints.py, 4 passed (2026-12-29) | 2026-12-29 |
| Reviewed | Reviewer: pending | | pending | |
| Shipped | Developer: pending | | pending | |
| Verified | Developer: pending | | pending | |
