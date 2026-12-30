---
# dbt-virtual-0062
title: 'Releases are sealed with registry_write_mode per_model'
status: completed
type: bug
created_at: 2026-12-30T00:00:00Z
updated_at: 2026-12-30T00:00:00Z
---

With `registry_write_mode: per_model`, `dbt-virtual build --release` neither completed nor sealed the release, so `promote`
refused it. Found while testing PR 64.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: Yuri Olive | `promote` refuses every release built in `per_model` mode | chat answer after PR #64 | 2026-12-30 |
| Built | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | the mode only decides who writes the rows; the release step is shared | PR #65 | 2026-12-30 |
| Proven | CI | a `per_model` release is complete, sealed and promoted; rebuilt, it holds one version per object; a failed rebuild unseals it. Both real-dbt tests fail on older code (`a1a8ef8`, `704b7e4`) | L3: `test_a_release_is_complete_and_sealed_in_both_registry_modes` and `test_a_release_built_again_holds_one_version_and_a_failed_rebuild_unseals_it` (real dbt-duckdb); BigQuery on the macros only: `tests/test_promote_guards.py`, `tests/test_registry_batch.py` | 2026-12-30 |
| Reviewed | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive (asked for the review loop) | five rounds, no blocking finding in the last two; the fixes of the fifth were tested, not reviewed again; no second person read it | the answering comment on PR #65 | 2026-12-30 |
| Shipped | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | asked to merge once the review loop converged | merge of PR #65 | 2026-12-30 |
| Verified | pending | | pending: first `per_model` release on real BigQuery | |
