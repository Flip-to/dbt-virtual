# dbt-virtual-0045
title: 'drop-env and promote guard every persistent environment, not only the base'
status: completed
type: task
created_at: 2026-12-28T00:00:00Z
updated_at: 2026-12-28T00:00:00Z
---

Items 10, 11 and 13 of the ranked list in `docs/findings/20261228_ci_only_readiness_review.md`. Decision:
`docs/decisions/20261228_listed_envs_are_persistent.md`.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: Yuri Olive | with a staging base, prod could be dropped and promoted into unaudited | chat request: open the PRs, review, merge | 2026-12-28 |
| Built | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | environments listed in env_schemas are persistent; CLI defaults follow base_environment | Flip-to/dbt-virtual#48 | 2026-12-28 |
| Proven | CI | with a staging base, prod keeps its guards | L3: `test_a_persistent_staging_as_base_environment`, real dbt-bigquery on the emulator: CI on the merged head | 2026-12-28 |
| Reviewed | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | the author's own review, three rounds until no blocking finding: no second person read it | review comment on Flip-to/dbt-virtual#48 | 2026-12-28 |
| Shipped | Developer: Yuri Olive | asked for the PRs to be reviewed and merged | merge of Flip-to/dbt-virtual#48 | 2026-12-28 |
| Verified | pending | | pending: first downstream use of a release with this fix | |
