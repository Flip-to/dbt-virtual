---
# dbt-virtual-0059
title: promote --fill
status: in-progress
type: task
priority: high
created_at: 2026-12-29T00:00:00Z
updated_at: 2026-12-29T00:00:00Z
---

PR 8 of `docs/specs/20261229_interval_tracking.md`. Not done: the spec's windowed `rebuild` table refill, ranges in
`plan` (they are in `promote --fill --dry-run`), `rollback` listing missing days, and the comparison with a full
build on a real downstream model in a sandbox.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: repository owner | finish the interval tracking spec, stacked | chat request | 2026-12-29 |
| Built | Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by the owner | complete a release before promoting it | branch claude/determined-curie-jvrkfp-promote-fill | 2026-12-29 |
| Proven | Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by the owner | the filled tables hold all days, the target changes only at the end | L3: tests/test_dbt_duckdb_promote_fill.py, 2 passed (2026-12-29) | 2026-12-29 |
| Reviewed | Reviewer: pending | | pending | |
| Shipped | Developer: pending | | pending | |
| Verified | Developer: pending | | pending | |
