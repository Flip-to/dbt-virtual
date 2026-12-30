---
# dbt-virtual-0055
title: Record which days each interval table holds
status: in-progress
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
| Proven | CI | the recorded days match what each run wrote | pending | |
| Reviewed | Reviewer: pending | | pending | |
| Shipped | Developer: pending | | pending | |
| Verified | Developer: pending | | pending | |
