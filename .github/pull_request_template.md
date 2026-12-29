<!-- Title: `<type>(<scope>): <what changes>`, for example `fix(promote): refuse a table with missing days`.
     Types: feat, fix, docs, ci, test, refactor, perf, build, chore, revert, release. The scope is optional.
     CI checks the title and this description (docs/conventions/pull_requests.md). -->

## Summary

<!-- What changed and why. One or two sentences. -->

## Ticket

<!-- The bean this PR carries (`dbt-virtual-NNNN`, a file in `.beans/`), plus an issue or ticket if there is one. -->

## Based on

<!-- `main`, or `#NNN` if this is stacked on another PR. -->

- main

## Mechanism

<!-- For a fix: why the defect exists, at the level of the expression or the macro that is wrong.
     For a feature: the one design fact a reviewer needs before reading the diff. -->

## Specs and decisions

<!-- Which docs/specs/, docs/decisions/ and docs/tech_debt/ files this PR adds, implements, changes or
     contradicts, and any question the owner still has to answer. Or "None". -->

## Changes

<!-- Bulleted list of notable changes. -->

-

## Side effects

<!-- What a project that upgrades to this version will notice. Answer all four lines ("no" is an answer),
     or replace them with one line: "None: <reason>", for example "None: docs only". -->

- **Breaking change:** <!-- what a project must change to upgrade, or no -->
- **Fingerprints:** <!-- which models get a new physical name, and so a rebuild, or unchanged -->
- **Registry:** <!-- columns or meanings that change in the registry tables, and how old rows are read, or unchanged -->
- **Warehouse cost:** <!-- extra queries, scans or copies, with the number you measured, or unchanged -->

## Blast radius

<!-- Which commands, macros and adapters go through the changed code, and what was not touched on purpose. -->

-

## Test plan

<!-- What was added, on which warehouses it ran, and proof that it fails without the fix.
     A green tick alone proves nothing. -->

- Added:
- Fails without the change:

## Known open

<!-- What this PR did not verify, and what it would take to verify it. -->

- None.

## Not in this PR

<!-- Deliberately left out, with the bean or issue that holds it. -->

- None.

## Corrections

<!-- Append-only. When a claim in an earlier version of this description was wrong, correct it here. -->

- None.
