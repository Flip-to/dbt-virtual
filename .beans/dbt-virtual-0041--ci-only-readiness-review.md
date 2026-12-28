---
# dbt-virtual-0041
title: 'Review: is dbt-virtual ready for a CI-only use, and does it follow the downstream rules?'
status: in-progress
type: task
created_at: 2026-12-28T00:00:00Z
updated_at: 2026-12-28T00:00:00Z
---

Review of `b17e1b2` (0.2.3) before a downstream project relies on the package in CI only, for table and
incremental models, with production untouched. No package code changes here.

- Findings, with commands and output: `docs/findings/20261228_ci_only_readiness_review.md`.
- New tech debt, one file per gap: `concurrent_builds_share_unregistered_tables`,
  `build_select_ignores_state_and_defer`, `defer_blocked_by_other_env_table`, `drop_env_keeps_candidate_releases`,
  `virtual_gate_not_per_materialization`, `window_vars_change_fingerprints`,
  `gc_expire_env_days_ignored_multi_location`, `diff_data_needs_dbt_on_path`,
  `ci_paths_untested_on_bigquery`, `prod_unguarded_when_base_is_not_prod`, `cli_defaults_assume_prod_base`.
- Extended the same day with the next stages: a persistent `staging` as base environment, then promotion to prod.

## Left for the fixes

- [x] Yuri Olive approved opening the PRs, the review loop and the merges, in the ranked order (chat, 2026-12-28).
- [ ] Each fix adds the `TECH_DEBT(<slug>)` marker or pays the item, with a BigQuery emulator test.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: Yuri Olive | assurance on tests and rules before CI relies on the package | chat request | 2026-12-28 |
| Built | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | review only, no code change | branch claude/beautiful-dhawan-edcdfb | 2026-12-28 |
| Proven | pending | the findings are probes and test runs, listed in the findings file; no fix exists to prove yet | `docs/findings/20261228_ci_only_readiness_review.md` | |
| Reviewed | pending | | pending | |
| Shipped | pending | | pending | |
| Verified | n/a: documentation only | | | |
