---
status: accepted
kind: developer
who: "Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by Yuri Olive (the spec; the PR's own choices are pending its review)"
ticket: None
spec: docs/specs/20261229_interval_tracking.md
---

# `promote --fill` builds the missing days in the release's environment

## Context

PR 8 of `docs/specs/20261229_interval_tracking.md`. `promote` refuses a table that misses days; `--fill` completes
it first.

## Decision

- The builds run in `--from`, with the fingerprints the release registered, and only when the code still has them.
- One `dbt build` per continuous range; repeated while a build changes what is missing, then the normal promote.
- The ranges are shown by `promote --fill --dry-run`.

## Why

`ref()` reads the views of the current environment, so a fill that ran as the target would build a changed child
from the old parent. The spec says `plan` shows the ranges; `plan` has no release, so the dry run shows them.

## Alternatives

- Fill in the target environment: wrong parents, and production would serve a partial table.
- A separate fill command: two steps where a person means one.

## Impact

`--fill` spends warehouse time, bounded by `--max-fill-days`. Not covered: a `rebuild` or `preview_only` table built
partially, another location (`--source-location`).

## Who

Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), 2026-12-29.
