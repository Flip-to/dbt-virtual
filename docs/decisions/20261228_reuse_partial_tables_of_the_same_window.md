---
status: accepted
kind: developer
who: "Developer: Yuri Olive"
ticket: None
spec: None
prs: [PRNUM]
---

# A PR environment may reuse a partial table built with exactly the same window

## Context

A build over a date window (`partial_build_vars`) marks every table `partial`, and `plan` / `build` never reused a
partial table. A CI job that always passes a window therefore rebuilt everything, also on the second push of the
same PR (`docs/tech_debt/window_vars_change_fingerprints.md`).

## Decision

- The registry records the window in `build_window`, next to `build_quality`: the values of the `partial_build_vars`
  that are set, plus `--start` / `--end`. It is empty for `--empty`, for `_dbt_virtual_partial: true` and in rows
  written before the column existed; a partial table with no recorded window is never reused.
- `plan` and `build` reuse a partial table when its window equals the one in their `--vars`. The base environment and
  the environments listed in `env_schemas` never do.
- Nothing else about a partial table changes: it is not promoted, not cloned as an incremental seed, and not read by
  a deferred `ref()`.
- The pointer of a reused table takes the quality and window the table was built with.

## Why

With the same code and the same window, the build would produce the table that already exists, so the reuse saves
the scan and loses nothing. The fingerprint alone is not enough: `--empty` renders the same SQL as a full build.

## Alternatives

- Put the window into the `build_quality` value (`partial:<window>`): an older version of the package compares the
  value with `partial`, so it would have promoted such a table.
- Require the same window only for the models it affects. More reuse, also between PRs with different dates, but a
  var can change the data without appearing in the compiled SQL. Left open in the tech debt above.

## Impact

- Reuse needs a window that stays the same: set it from the PR's creation date, not from today.
- The table keeps the source data of the day it was built, like any reused table.
- A window var set outside `--vars` (for example in `dbt_project.yml`) is recorded but not matched: no reuse.
- An existing registry gets the column on its next use (`ALTER TABLE ... ADD COLUMN IF NOT EXISTS`).

## Who

Developer: Yuri Olive chose the reuse for the same window (chat, 2026-12-28); design by Agent: Claude (session
063ef052-160e-4993-bb03-b089ee12c219).
