---
# dbt-virtual-0043
title: "Two builds of the same new incremental no longer drop each other's table"
status: completed
type: task
created_at: 2026-12-28T00:00:00Z
updated_at: 2026-12-28T00:00:00Z
---

Item 1 of the ranked list in `docs/findings/20261228_ci_only_readiness_review.md`; pays
`docs/tech_debt/concurrent_builds_share_unregistered_tables.md`. Design:
`docs/decisions/20261228_build_leases_per_physical_table.md`.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: Yuri Olive | a PR can delete a table another PR is using, with both jobs green | chat request: open the PRs, review, merge | 2026-12-28 |
| Built | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | lease per physical table in _locks | Flip-to/dbt-virtual#46 | 2026-12-28 |
| Proven | CI | two overlapping builds: the second is refused, the first keeps its table | L3: `test_two_overlapping_builds_never_drop_each_others_table`, real dbt-bigquery on the emulator: local run on 778fa89 (2026-12-28); CI on the merged head | 2026-12-28 |
| Reviewed | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | the author's own review, five rounds until no blocking finding: no second person read it | review comment on Flip-to/dbt-virtual#46 | 2026-12-28 |
| Shipped | Developer: Yuri Olive | asked for the PRs to be reviewed and merged | merge of Flip-to/dbt-virtual#46 | 2026-12-28 |
| Verified | pending | | pending: first downstream use of a release with this fix | |
