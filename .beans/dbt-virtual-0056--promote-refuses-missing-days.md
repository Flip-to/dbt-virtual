---
# dbt-virtual-0056
title: Promote refuses a tracked table that misses days
status: in-progress
type: task
priority: high
created_at: 2026-12-29T00:00:00Z
updated_at: 2026-12-29T00:00:00Z
---

PR 5 of `docs/specs/20261229_interval_tracking.md`.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: repository owner | finish the interval tracking spec, stacked | chat request | 2026-12-29 |
| Built | Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by the owner | promotion judges tracked tables by their days | branch claude/determined-curie-jvrkfp-promote-days | 2026-12-29 |
| Proven | CI | an incomplete table is refused and a completed one promoted | pending | |
| Reviewed | Reviewer: pending | | pending | |
| Shipped | Developer: pending | | pending | |
| Verified | Developer: pending | | pending | |
