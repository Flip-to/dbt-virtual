---
# dbt-virtual-0042
title: Limit virtualization to a list of materializations
status: completed
type: feature
created_at: 2026-12-28T00:00:00Z
updated_at: 2026-12-29T00:00:00Z
---

`vars.dbt_virtual.virtual_materializations`, applied by `is_virtual_node` in Jinja and in Python, so a project can
flag a folder with `+virtual_env: true` and virtualize only its tables and incrementals.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: Yuri Olive | use dbt-virtual toward a staging env, CI first | Claude Code chat request | 2026-12-28 |
| Built | Agent: Claude (session 9b214553-4ecf-4e20-a040-658dd77a7ce0), approved by Yuri Olive | one var read by the macros and the CLI, so a folder flag virtualizes only the listed materializations | Flip-to/dbt-virtual#45 | 2026-12-28 |
| Proven | CI | models outside the list are built as plain dbt, and release actions leave excluded views alone | L3: `tests/test_virtual_materializations.py`, CI on the head merged with `main` | 2026-12-29 |
| Reviewed | Agent: Claude (session 9b214553-4ecf-4e20-a040-658dd77a7ce0), approved by Yuri Olive | the author's own review, three rounds until no blocking finding: no second person read it | review comment on Flip-to/dbt-virtual#45 | 2026-12-28 |
| Shipped | Developer: Yuri Olive | asked for the PR to be merged | merge of Flip-to/dbt-virtual#45 | 2026-12-29 |
| Verified | pending | | pending: first downstream use of a release with this | |

## Summary of Changes

`vars.dbt_virtual.virtual_materializations` limits which models are virtualized (Flip-to/dbt-virtual#45).
