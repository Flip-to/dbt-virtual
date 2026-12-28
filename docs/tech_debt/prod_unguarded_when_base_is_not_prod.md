---
status: paid
paid_by: Flip-to/dbt-virtual#PRNUM
area: lifecycle
impact: high
effort: s
bean: dbt-virtual-0041
---

# With `base_environment: staging`, prod loses its guards

## What

The guards that protect production are written for `base_environment`, not for production:

- `virtual_drop_env` refuses only `base_environment` (`macros/lifecycle/operations.sql:1010-1013`).
- `promote` audits by default only when `--to` is `base_environment` (`src/dbt_virtual/cli.py:770-781`).

## Resolution (2026-12-28)

`drop-env` refuses an environment listed in `env_schemas` unless `--allow-listed` is passed, and `promote` audits by
default into one (`docs/decisions/20261228_listed_envs_are_persistent.md`). Tested on the BigQuery emulator:
`test_a_persistent_staging_as_base_environment`. The rest of this file describes the code at `b17e1b2`.

## Why it exists

`base_environment` was assumed to be production. A persistent staging that PR environments start from makes it
`staging`.

## Consequence

Probe on the BigQuery emulator (commit 241b0fc) with real dbt-bigquery, 2026-12-28, `base_environment: staging`,
`prod` listed in `env_schemas`:

- `promote --from staging --to prod` exited 0 and printed no audit line.
- `drop-env --env prod --target staging` exited 0, logged `Dropping schema ..._prod of env=prod`, and the prod
  dataset of views was gone, with its rows in `_environments`. The physical tables stay.

`tests/test_promote_guards.py:399-403` asserts the missing audit as the intended default.

## Fix

Refuse `drop-env` for any environment listed in `env_schemas` unless a flag says so, and audit by default when the
target is `base_environment` or a listed environment. Test on the BigQuery emulator.

## Workaround meanwhile

Always pass `--audit` when promoting to prod, and give the CI service account no delete right on prod datasets.
