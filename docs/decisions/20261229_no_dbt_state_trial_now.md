---
status: accepted
kind: developer
who: "Developer: Yuri Olive"
ticket: None
spec: docs/specs/20261229_interval_tracking.md
prs: [52]
---

# Keep building dbt-virtual, and do not try dbt State now

## Context

dbt State, the paid successor of state-aware orchestration, also avoids building a model again when nothing changed. The
spec compares the two, with sources, in its section "Build or buy".

## Decision

Keep building dbt-virtual. Do not start a dbt State trial in CI now.

## Why

The goal is a replacement for SQLMesh: environments behind views, promotion, rollback, and knowing which days a table
holds. The dbt State pages read on 2026-12-29 describe none of these.

## Alternatives

- Replace dbt-virtual with dbt State. Better at skipping unchanged models and tests, but it leaves the goal above open.
- Try it in CI next to dbt-virtual, free for 30 days for a new organization. It needs an account and an agreement that
  SQL text goes to the vendor, and running the two together is not tested.

## Impact

We maintain this code ourselves, and what dbt State would save in CI stays unmeasured. Revisit if CI cost becomes the
goal, or if dbt State documents partial tables and promotion.

## Who

Developer: Yuri Olive accepted the spec "com as três escolhas propostas" (chat, 2026-12-29, relayed by the session that
coordinates this work). Proposed by Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219).
