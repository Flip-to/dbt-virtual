---
status: accepted
kind: developer
who: "Developer: Yuri Olive"
ticket: None
spec: docs/specs/20261229_interval_tracking.md
prs: [52]
---

# History copied from production is promoted, and its days are listed

## Context

An incremental model with a new fingerprint starts as a clone of the production table (`SEED_INCREMENTAL`): old history
made by the old code, new days made by the new code. Once days are recorded per table, dbt-virtual can tell the two apart
and must decide whether the copied days count for promotion.

## Decision

For models that declare `interval`, copied days count as present. They are recorded with `origin` = `inherited`, and
`promote` lists them. Not built yet: PRs 4 and 5 of the spec's rollout implement it.

## Why

It is what promotion already does today, without saying so. Listing the days makes the mix visible at no cost, and the
person who promotes can still rebuild them.

## Alternatives

- Rebuild every copied day before promotion. All days would come from the new code, but each change to an incremental
  model would cost a whole build, which is what the clone avoids.

## Impact

A promoted table can hold days made by two versions of the code, as today. Revisit if a promoted change turns out to
need its history rebuilt and the list was not enough to notice it.

## Who

Developer: Yuri Olive accepted the spec "com as três escolhas propostas" (chat, 2026-12-29, relayed by the session that
coordinates this work). Proposed by Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219).
