---
status: open
area: lifecycle
impact: low
effort: s
bean: dbt-virtual-0041
---

# A view built with `--defer` can lose its parent's table to `gc`

## What

`deferred_parent_relation` (`macros/routing/virtual_routing.sql`) may resolve a parent to its shared physical table
without giving this environment a pointer to it. `gc` keeps a table only while an environment or a retained release
points at it.

## Why it exists

A pointer row for a model the user did not select would make the environment look as if it had built it.

## Consequence

By reading, not reproduced: when the environments and releases that point at the parent are gone and `gc` drops the
table, a *view* built on it fails when queried. A table or an incremental copied its data already and is not affected.

## Fix

Write a pointer for the parent, or have `gc` keep every table a registered view reads.

## Workaround meanwhile

Select the parent too (`--select +my_view`), or rebuild the view.
