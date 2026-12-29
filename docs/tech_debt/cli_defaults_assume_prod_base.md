---
status: paid
paid_by: Flip-to/dbt-virtual#48
area: lifecycle
impact: medium
effort: s
bean: dbt-virtual-0041
---

# CLI defaults say `prod` where they mean `base_environment`

## What

`init-env --from`, `status --base-env` and `run --base-env` default to the literal `prod`
(`src/dbt_virtual/cli.py:1386`, `:1355`, `:1204`), whatever `base_environment` says. `run` also has no `--vars` and no
`--target` (`cli.py:1197-1222`), which `plan` and `build` have.

## Resolution (2026-12-28)

`init-env --from` and `status --base-env` default to `base_environment`, `run --base-env` is ignored (it never had an
effect), and `run` has `--vars` and `--target`. Tested on the BigQuery emulator:
`test_a_persistent_staging_as_base_environment`. The rest of this file describes the code at `b17e1b2`.

## Why it exists

Production was the only base environment used or tested. No test starts an environment from another base.

## Consequence

With `base_environment: staging`, a command without the extra flag asks about an environment that may not exist.
`run --env staging --vars '{...}'` exits 2 with `unrecognized arguments: --vars` (BigQuery emulator, 2026-12-28), so a
staging built with vars cannot be refreshed with the same ones; a var a model reads would also change its
fingerprint, which `run` refuses (read from the code, `cli.py:714-727`).

## Fix

Default the three flags to the rendered `base_environment`, and add `--vars` and `--target` to `run`.

## Workaround meanwhile

Pass `--from staging` and `--base-env staging` in every call.
