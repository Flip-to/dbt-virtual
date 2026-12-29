---
status: accepted
kind: developer
who: "Agent: Claude (session 9b214553-4ecf-4e20-a040-658dd77a7ce0), approved by Yuri Olive"
ticket: None
prs: [Flip-to/dbt-virtual#45]
---

# Virtualization can be limited to a list of materializations, by one var read on both sides

## Context

`+virtual_env: true` on a folder flags every node in it, views and routines included. A project that
wants only tables and incrementals virtualized had to gate its own routing macros, while the package
hooks and the CLI still treated the other flagged nodes as virtual.

## Decision

`vars.dbt_virtual.virtual_materializations` is an optional list of materialization names. Unset keeps
the previous behaviour. `is_virtual_node` in Jinja and in Python both apply it. No Jinja inside it.

## Why

One setting read by both sides keeps what dbt routes and what the CLI fingerprints the same. Python
does not render Jinja, so a Jinja value is refused instead of read differently by the two.

## Alternatives

- Set `virtual_env` per model or folder: dbt cannot set it by materialization in `dbt_project.yml`.
- Gate only in the consumer's routing macros: the package hooks and the CLI would not see it.

## Impact

No change for a project that does not set it. Changing the list changes which nodes have a
fingerprinted physical table.

## Who

Developer decision. Agent: Claude (session 9b214553-4ecf-4e20-a040-658dd77a7ce0), asked for by
Yuri Olive in chat on 2026-12-28 as part of using dbt-virtual toward a staging environment.
