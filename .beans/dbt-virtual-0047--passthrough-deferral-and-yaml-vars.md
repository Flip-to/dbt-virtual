---
# dbt-virtual-0047
title: 'The passthrough compiles with --defer, and --vars accepts YAML everywhere'
status: in-progress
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
| Proven | CI | L3: test_defer_with_state_selectors_and_a_parent_another_environment_built on real dbt-bigquery (emulator) | pending: CI run | |
| Reviewed | pending | | pending | |
| Shipped | pending | | pending | |
| Verified | pending | | pending: first downstream use of a release with this fix | |
