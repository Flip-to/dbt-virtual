---
# dbt-virtual-0047
title: 'The passthrough compiles with --defer, and --vars accepts YAML everywhere'
status: completed
type: task
created_at: 2026-12-28T00:00:00Z
updated_at: 2026-12-28T00:00:00Z
---

Two gaps reported from a run on real BigQuery (2026-12-28): `dbt-virtual build --vars '{a: false}'` failed with a
`JSONDecodeError`, and `dbt-virtual dbt build --defer --state <dir>` compiled for fingerprints without the deferral
options, so a model that calls `get_columns_in_relation` on a deferred parent could not compile.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: Yuri Olive | a CI job with --defer fails or needs DBT_DEFER in its environment | chat request: open the PRs, review, merge; the two gaps came from another agent session of the same work | 2026-12-28 |
| Built | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | same deferral options in the fingerprint compile and its cache key; one parser for --vars | Flip-to/dbt-virtual#50 | 2026-12-28 |
| Proven | CI | a model that reads its deferred parent's columns gets the fingerprint `build` gives it | L3: `test_defer_with_state_selectors_and_a_parent_another_environment_built`, real dbt-bigquery on the emulator: CI on the merged head | 2026-12-28 |
| Reviewed | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | the author's own review, two rounds until no blocking finding: no second person read it | review comment on Flip-to/dbt-virtual#50 | 2026-12-28 |
| Shipped | Developer: Yuri Olive | asked for the PRs to be reviewed and merged | merge of Flip-to/dbt-virtual#50 | 2026-12-28 |
| Verified | pending | | pending: first downstream use of a release with this fix | |
