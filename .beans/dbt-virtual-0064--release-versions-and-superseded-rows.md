---
# dbt-virtual-0064
title: 'A promoted release keeps its versions, and batch mode keeps the rows it replaces'
status: completed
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
| Built | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | refuse the build of a promoted release before it starts, and take out at the end what a run added to it; move the replaced rows to `<id>:superseded` | PR #68 | 2026-12-30 |
| Proven | CI | a promoted release gets no other version and no new object, and `gc` finds the table of a replaced version. Both real dbt-duckdb tests fail on `c7b94d2` in `batch` mode | L3: `test_a_promoted_release_keeps_its_versions` and `test_gc_finds_the_table_of_a_version_its_release_no_longer_has` (real dbt-duckdb, both registry modes); two real dbt-bigquery tests on the emulator; CI run 52823671110 on `ec1f296` | 2026-12-30 |
| Reviewed | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive (asked for the review loop) | six rounds, no blocking finding in the last; its fixes were tested, not reviewed again; no second person read it | the answering comment on PR #68 | 2026-12-30 |
| Shipped | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | asked to merge once the review loop converged | merge of PR #68 | 2026-12-30 |
| Verified | pending | | pending: first `build --release` of an already promoted release on real BigQuery | |
