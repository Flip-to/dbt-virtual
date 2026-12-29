---
status: accepted
kind: developer
who: "Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by Yuri Olive (the spec; the PR's own choices are pending its review)"
ticket: None
spec: docs/specs/20261229_interval_tracking.md
---

# A tracked `interval` table that a persistent environment uses has one writer

## Context

PR 6 of `docs/specs/20261229_interval_tracking.md`. An unchanged model has the same table in a PR and in
production, so a PR that fills days would change production with no promotion.

## Decision

- The writer is the first environment of `interval_writers` (then the base, then `env_schemas`) whose pointer, or
  `promoted` / `rolled_back` release, names the table.
- on-run-start refuses the whole run before it writes, when another environment would write the table.
- `--full-refresh` over a window is refused for such a table, also for its writer.

## Why

A dbt hook cannot skip one model, so the run stops and names the model to exclude. Every `rolled_back` release is
counted, including ones older than the retention of `gc`: a table may stay locked to its writer longer than
needed, which never changes data.

## Alternatives

- Skip the model silently: dbt has no way to do it from a hook, and the run would look complete.
- Exclude such models in the CLI: `build` already reuses unchanged models; `run` and bare dbt would not be covered.

## Impact

`dbt-virtual run --env staging` stops at tables that production uses, until they are excluded. Table models and
untracked incremental models are not covered.

## Who

Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), 2026-12-29.
