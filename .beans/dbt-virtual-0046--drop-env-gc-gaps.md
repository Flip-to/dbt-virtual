# dbt-virtual-0046
title: 'drop-env and gc free what a closed environment used'
status: completed
type: task
created_at: 2026-12-28T00:00:00Z
updated_at: 2026-12-28T00:00:00Z
---

Items 6, 7 and 9 of the ranked list in `docs/findings/20261228_ci_only_readiness_review.md`; pays the four
`docs/tech_debt/` files whose `paid_by` is this PR.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: Yuri Olive | tables of dropped environments stay in storage; an idle environment is not expired with several locations | chat request: open the PRs, review, merge | 2026-12-28 |
| Built | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | drop-env expires the candidates; gc expires once over every location; status and diff-data find dbt without PATH | Flip-to/dbt-virtual#49 | 2026-12-28 |
| Proven | CI | a dropped environment frees its tables, and can be built again under the same release | L3: `test_drop_env_frees_the_tables_of_its_releases_once_they_are_old_enough`, real dbt-bigquery on the emulator: CI on the merged head | 2026-12-28 |
| Reviewed | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | the author's own review, two rounds until no blocking finding: no second person read it | review comment on Flip-to/dbt-virtual#49 | 2026-12-28 |
| Shipped | Developer: Yuri Olive | asked for the PRs to be reviewed and merged | merge of Flip-to/dbt-virtual#49 | 2026-12-28 |
| Verified | pending | | pending: first downstream use of a release with this fix | |
