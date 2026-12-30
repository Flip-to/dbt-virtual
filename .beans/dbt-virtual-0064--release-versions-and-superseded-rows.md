---
# dbt-virtual-0064
title: 'A promoted release keeps its versions, and batch mode keeps the rows it replaces'
status: in-progress
type: bug
created_at: 2026-12-30T00:00:00Z
updated_at: 2026-12-30T00:00:00Z
---

Two points left open by PR 65. A promoted release built again with changed code held both versions of the object, so a
rollback to it deployed both. In `batch` mode a release built again deleted the rows of the versions it replaced, so `gc`
on DuckDB and PostgreSQL never dropped their tables, and the DDL of a replaced routine was lost.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: Yuri Olive | the points left open after PR #65 | chat answer after PR #67 | 2026-12-30 |
| Built | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | refuse the build of a promoted release before it starts; move the replaced rows to `<id>:superseded` | PR #68 | 2026-12-30 |
| Proven | pending | | | |
| Reviewed | pending | | | |
| Shipped | pending | | | |
| Verified | pending | | | |
