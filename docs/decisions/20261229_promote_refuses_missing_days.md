---
status: accepted
kind: developer
who: "Developer: Yuri Olive"
ticket: None
spec: docs/specs/20261229_interval_tracking.md
prs: [52]
---

# `promote` refuses missing days, and builds them only with `--fill`

## Context

With days recorded per table, `promote` can know that a table of the release misses days. It can stop, or build them.

## Decision

`promote` changes nothing when days are missing: it lists the models and the ranges and exits with an error. With
`--fill` it first builds them in the environment that made the release, then promotes. Not built yet: PRs 5 and 8 of the
spec's rollout implement it.

## Why

A fill spends warehouse money that the person who typed `promote` may not expect. The refusal shows the ranges first.

## Alternatives

- Fill by default, one command for everything. The cost would show up only on the bill.

## Impact

A release with missing days needs a second command, and an automated promotion must pass `--fill` on purpose. Revisit if
fills turn out to be routine and cheap.

## Who

Developer: Yuri Olive accepted the spec "com as três escolhas propostas" (chat, 2026-12-29, relayed by the session that
coordinates this work). Proposed by Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219).
