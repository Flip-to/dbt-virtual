# Pull requests: title and description

Every pull request follows this page. `scripts/check_pr_description.py` checks it, in the CI job `PR description`
(`.github/workflows/pr-description.yml`). Decision: `docs/decisions/20261229_pr_title_and_description_are_checked.md`.

## Title

`<type>(<scope>): <what changes>`, for example `fix(promote): refuse a table with missing days`.

- Types: `feat`, `fix`, `docs`, `ci`, `test`, `refactor`, `perf`, `build`, `chore`, `revert`, `release`.
- The scope is optional and in lower case: a command (`promote`), an area (`fingerprint`) or an adapter (`bigquery`).
- `!` before the colon marks a breaking change: `feat(cli)!: ...`.
- The title GitHub writes for a revert (`Revert "..."`) passes. Its description still has to be filled in.

## Description

`.github/pull_request_template.md` holds the sections. These must be there and filled in: Summary, Ticket, Mechanism,
Specs and decisions, Changes, Side effects, Blast radius, Test plan. The others are there to help.

- **Ticket** names the bean the PR carries (`dbt-virtual-NNNN`, with its file in `.beans/`). Every PR has
  one (`.claude/rules/beans-tracking.md`).
- **Side effects** answers four lines (Breaking change, Fingerprints, Registry, Warehouse cost), or says
  `None: <reason>`.

The check cannot tell whether what you wrote is true. `.claude/rules/evidence.md` applies to every claim.

Check a description before you open the PR:

```bash
uv run python scripts/check_pr_description.py --title "fix(promote): ..." --body-file body.md
```

## Who is let through

- Pull requests opened by `dependabot[bot]`: the job runs and passes, so a required check never blocks them.
- Pull requests created before 2026-12-30 (UTC): they get warnings.

## Stopping a bad `gh pr create` early (optional)

`.claude/hooks/pr_create_check.py` runs the same check inside Claude Code, before the PR exists. It is not turned on
in this repository. To turn it on, add this to `.claude/settings.json` (everyone) or `.claude/settings.local.json`
(only you):

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash|PowerShell",
        "hooks": [
          {
            "type": "command",
            "command": "uv run --no-project --quiet python \"$CLAUDE_PROJECT_DIR/.claude/hooks/pr_create_check.py\"",
            "timeout": 20
          }
        ]
      }
    ]
  }
}
```

It judges `gh pr create` alone or after a `git push`, `commit`, `add`, `fetch` or `status`, and lets everything else
through: a heredoc, a variable, a `cd` before it, another repository. To skip it, start the command with `ALLOW_PR_CREATE=1` (PowerShell:
`$env:ALLOW_PR_CREATE=1;`). It does not look up the bean's file; CI does. It starts Python on every shell call: 0.45 s
each on one Windows machine (measured on 2026-12-29).

## Making the check required

A failing check stops nobody until a repository admin makes it required. In GitHub: Settings, Rules, Rulesets, New branch
ruleset; set "Enforcement status" to Active; target the default branch; turn on "Require status checks to pass" and
add `PR description`. `CI ok`, the job that sums up `ci.yml`, can be added in the same place. To confirm, a PR with a red
`PR description` must show that merging is blocked. A PR that was already open needs an edit or a push before the check
reports on it.
