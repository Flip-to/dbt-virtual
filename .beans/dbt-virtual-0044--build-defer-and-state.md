---
# dbt-virtual-0044
title: 'dbt-virtual build works with --defer, --state and state selectors'
status: in-progress
type: task
created_at: 2026-12-28T00:00:00Z
updated_at: 2026-12-28T00:00:00Z
---

Items 2 and 3 of the ranked list in `docs/findings/20261228_ci_only_readiness_review.md`; pays
`docs/tech_debt/defer_blocked_by_other_env_table.md` and
`docs/tech_debt/build_select_ignores_state_and_defer.md`.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: Yuri Olive | a CI selection (state:modified, --defer) fails or depends on what other PRs built | chat request: open the PRs, review, merge | 2026-12-28 |
| Built | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | state flags in every dbt call; ref() reads the shared table when the parent is deferred but built | Flip-to/dbt-virtual#47 | 2026-12-28 |
| Proven | CI | L3: tests on real dbt-duckdb and dbt-bigquery (emulator) | pending: CI run | |
| Reviewed | pending | | pending | |
| Shipped | pending | | pending | |
| Verified | pending | | pending: first downstream use of a release with this fix | |
