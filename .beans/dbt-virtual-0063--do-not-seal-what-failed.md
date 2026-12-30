---
# dbt-virtual-0063
title: 'A release is not sealed with a version that failed'
status: in-progress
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
| Built | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | the failed build marks the version, the seal checks the mark | PR pending | 2026-12-30 |
| Proven | pending | | | |
| Reviewed | pending | | | |
| Shipped | pending | | | |
| Verified | pending | | | |
