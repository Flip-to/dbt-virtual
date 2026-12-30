---
# dbt-virtual-0063
title: 'A release is not sealed with a version that failed'
status: completed
type: bug
created_at: 2026-12-30T00:00:00Z
updated_at: 2026-12-30T00:00:00Z
---

After a failed `build --release`, a later successful build of the same release sealed it even when it did not run what
failed, so `promote` could ship a version whose test had failed. Left open by PR 65.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: Yuri Olive | a version that failed a test can reach production | chat answer after PR #65 | 2026-12-30 |
| Built | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | the failed build marks the version, the seal checks the mark | PR #67 | 2026-12-30 |
| Proven | CI | after a failure, a build that does not run what failed does not seal the release, under any id, and a rebuild or `dbt retry` clears it. The extended test fails on `7ae4107` | L3: `test_a_release_built_again_holds_one_version_and_a_failed_rebuild_unseals_it` and `test_what_failed_is_sealed_once_it_passes` (real dbt-duckdb, both registry modes, run on `8acf342`); BigQuery on the macros only: `tests/test_promote_guards.py`, `tests/test_registry_batch.py`, `tests/test_multi_region.py` | 2026-12-30 |
| Reviewed | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive (asked for the review loop) | two rounds, no blocking finding in either; the fixes of the second were tested, not reviewed again; no second person read it | the answering comment on PR #67 | 2026-12-30 |
| Shipped | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | asked to merge once the review loop converged | merge of PR #67 | 2026-12-30 |
| Verified | pending | | pending: first failed and repeated `build --release` on real BigQuery | |
