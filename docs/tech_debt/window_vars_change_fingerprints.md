---
status: open
area: fingerprinting
impact: medium
effort: m
bean: dbt-virtual-0041
---

# A CI date window in a var changes fingerprints every day, or marks every table partial

## What

Virtual models hash their compiled SQL (`compute_node_fingerprint`, `src/dbt_virtual/fingerprint.py:414`), so a var
such as `backfill_end` rendered into the SQL is part of the fingerprint, and children inherit it. Listing the var in
`partial_build_vars` does not remove it from the hash; it marks every table of the run `partial`, and the planner
never reuses a partial table (`src/dbt_virtual/planner.py:199-200`).

The code marker `TECH_DEBT(window_vars_change_fingerprints)` is not in place yet: the review that wrote this file
was not allowed to change package code (2026-12-28). Add it at `compute_node_fingerprint` with the fix.

## Why it exists

It is deliberate for production: a windowed table must never be promoted as a full one
(`docs/decisions/20261104_promotion_guards.md`). A CI-only use has no promotion and wants the opposite.

## Consequence

Probe with dbt-duckdb, 2026-12-28: `up` renders `var('backfill_end')`, `down` reads `up`. Planning with `2026-12-27`
and then `2026-12-28` changed both fingerprints (`up` b83abdff1092 to 9e7aee502314, `down` b58541cd52e7 to
b88a584fd582).

A CI job that passes today's date as a var gives every model that renders it, and everything below it, a new table
each day. How many models that is downstream was not counted.

With `partial_build_vars` set as the configuration reference suggests, REUSE is zero even within one day. Without
it, REUSE works only between runs that use the same dates.

## Fix

Not decided. One option: a CI mode in which partial tables may be reused by an environment built with the same
values of `partial_build_vars` (the values become part of the match instead of a veto).

## Workaround meanwhile

Pin the window for the life of the PR (for example from the PR's creation date) instead of the current date, and
leave the vars out of `partial_build_vars` in an environment that is never promoted.
