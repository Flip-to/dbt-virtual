---
# dbt-virtual-0054
title: 'One writer per interval table: a lease per run'
status: in-progress
type: task
created_at: 2026-12-29T00:00:00Z
updated_at: 2026-12-29T00:00:00Z
---

PR 3 of `docs/specs/20261229_interval_tracking.md`. Only models that declare `interval` are affected.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: Yuri Olive | make dbt-virtual state of the art against SQLMesh and dbt State | chat request, relayed by the parent session | 2026-12-29 |
| Built | Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by pending: the owner's review | run lease and model check | branch claude/determined-curie-jvrkfp-run-lease | 2026-12-29 |
| Proven | CI | a second writer stops before it writes | L3: `tests/test_dbt_duckdb_run_leases.py`, 4 failed without the macros | 2026-12-29 |
| Reviewed | pending | | pending | |
| Shipped | pending | | pending | |
| Verified | pending | | pending: first declared model downstream | |
