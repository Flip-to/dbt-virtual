---
status: accepted
kind: developer
who: "Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), approved by Yuri Olive (the spec; the PR's own choices are pending its review)"
ticket: None
spec: docs/specs/20261229_interval_tracking.md
---

# `interval` models are hashed from SQL compiled with two fixed dates

## Context

PR 7 of `docs/specs/20261229_interval_tracking.md`. A window in `--vars` is part of the compiled SQL, so every window
named another table and recorded days never added up.

## Decision

- Behind `fingerprint_without_interval_vars`, a second `dbt compile` with `2000-01-01` / `2000-01-02` in the
  `interval_vars` gives the SQL that `interval` models are hashed from.
- Those models also get no window key in their table name. When a parent is left out or is not virtual, the name is
  the environment's own, without the window.
- A PR environment does not build into an incomplete table that the base environment points at; it reuses it.

## Why

Hashing the compiled SQL with fixed values keeps everything else that shapes it (macros, targets, other vars) in
the name. Replacing the values in the text would guess where the dates landed.

## Alternatives

- Hash the raw SQL: macros and vars that change the result would leave the name unchanged.
- Always on: it renames every `interval` table that holds the window, so a project has to choose it.

## Impact

One more compile per command. The window must not change anything but which days are written: a model that uses
it otherwise would share a table between different results.

## Who

Agent: Claude (session 01JdL4wNRVUN2WxXaioqombc), 2026-12-29.
