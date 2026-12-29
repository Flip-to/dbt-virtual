---
status: accepted
kind: developer
who: "Developer: Yuri Olive"
ticket: None
spec: None
prs: [48]
---

# Environments listed in `env_schemas` are persistent: guarded like the base

## Context

`drop-env` refused only `base_environment`, and `promote` audited by default only when promoting into it. Both
assumed the base is production. With a persistent staging that PR environments start from, the base is `staging`:
`drop-env --env prod` dropped the production view dataset and `promote --to prod` ran no audit (BigQuery emulator,
2026-12-28, `docs/tech_debt/prod_unguarded_when_base_is_not_prod.md`).

## Decision

An environment listed in `vars.dbt_virtual.env_schemas` is persistent. `drop-env` refuses it unless
`--allow-listed` is passed, and `dbt-virtual promote` audits by default when it is the target. The base environment is
still refused, with no flag. `init-env` refuses both once they have objects, because it promotes with no audit, lock or
seal check. `init-env --from` and `status --base-env` default to `base_environment`.

The audit default belongs to the CLI. `dbt run-operation virtual_promote` still audits only with `audit: true`, as before.

## Why

`gc --expire-env-days` already treats listed environments this way, and `prod` is listed in every documented setup,
so production is covered without a new setting. PR environments get their schema by rule and need no entry.

## Alternatives

- A `protected_environments` setting: one more list to keep in step with `env_schemas`, and unsafe until set.
- Protect the name `prod`: misses projects that call it something else.

## Impact

- A project that lists throwaway environments must pass `--allow-listed` to drop them.
- Pointing an existing `staging` at `prod` again needs `promote --from prod --to staging --release <release>`, not `init-env`.
- `promote` into a listed `staging` now audits by default; `--no-audit` turns it off.

## Who

Developer decision: Yuri Olive, 2026-12-28, in chat: approved fixing the ranked gaps of the review. The design was
chosen by Claude (session 063ef052-160e-4993-bb03-b089ee12c219) and is open to review in the PR.
