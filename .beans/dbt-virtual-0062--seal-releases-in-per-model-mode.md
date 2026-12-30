---
# dbt-virtual-0062
title: 'Releases are sealed with registry_write_mode per_model'
status: in-progress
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
| Built | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | the mode only decides who writes the rows; the release step is shared | PR pending | 2026-12-30 |
| Proven | pending | | | |
| Reviewed | pending | | | |
| Shipped | pending | | | |
| Verified | pending | | | |
