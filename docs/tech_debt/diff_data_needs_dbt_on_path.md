---
status: paid
paid_by: Flip-to/dbt-virtual#PRNUM
area: ci
impact: low
effort: s
bean: dbt-virtual-0041
---

# `diff-data` and state capture call `dbt` by name

## What

Every dbt call of the CLI goes through `_dbt_command()` (`src/dbt_virtual/cli.py:184-186`), which falls back to
`python -m dbt.cli.main` when `dbt` is not on `PATH`, except two: `cmd_diff_data` (`cli.py:884`) and
`_capture_state` (`cli.py:913`) start `"dbt"` directly.

## Resolution (2026-12-28)

Both calls use `_dbt_command()` (`test_commands_that_capture_output_find_dbt_without_path_and_keep_the_target`). It did fail on Windows
too: `status` could not start dbt from an unactivated virtualenv (`FileNotFoundError`, 2026-12-28).
The rest of this file describes the code at `b17e1b2`.

## Why it exists

Not known; both calls capture output, which `_run_dbt` does not do.

## Consequence

On Linux, `dbt-virtual status`, `run` and `diff-data` should fail to start dbt when the CLI is called by its full
path without an activated virtualenv, while `plan` and `build` work. Read from the code, not run on Linux. On
Windows `status` did start dbt with no `dbt` on `PATH` (2026-12-28), where process creation also looks in the
running executable's folder.

## Fix

Use `[*_dbt_command(), ...]` in both places and add one test that runs with `dbt` off `PATH`.

## Workaround meanwhile

Activate the virtualenv, or put its `bin` / `Scripts` folder on `PATH`.
