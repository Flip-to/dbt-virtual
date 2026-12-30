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
Not done: the comparison with a full build on a real downstream model in a sandbox.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: repository owner | do what PR 8 left out | chat request | 2026-12-30 |
| Built | Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by the owner | complete the release, report gaps | branch claude/determined-curie-jvrkfp-fill-rest | 2026-12-30 |
| Proven | Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by the owner | a partial table between interval tables is rebuilt in order; gaps are listed | L3: tests/test_dbt_duckdb_fill_rest.py (2026-12-30) | 2026-12-30 |
| Reviewed | Reviewer: pending | | pending | |
| Shipped | Developer: pending | | pending | |
| Verified | Developer: pending | | pending | |
