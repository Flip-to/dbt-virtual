---
status: accepted
kind: developer
who: "Developer: Yuri Olive"
ticket: None
spec: None
prs: [57]
---

# CI checks the title and the description of every pull request

## Context

This repository had no template, and each PR described itself in its own way: PRs 51, 52, 53 and 55 share almost no heading
(read on 2026-12-29). Most titles followed no format. A downstream project already has a template and a CI job that
fails a PR whose sections are missing or empty.

## Decision

- `.github/pull_request_template.md` and `scripts/check_pr_description.py` bring that check here, in a CI job named
  `PR description` that runs again when the title or the description is edited.
- The title must be `<type>(<scope>): <subject>`. The downstream project writes this down but does not check it. Here
  it is checked.
- Sections that only make sense for a warehouse project are dropped: deploy steps, customer impact, labels, and
  effects measured on production data. "Side effects" asks instead what a project that upgrades will notice: breaking
  change, fingerprints, registry and warehouse cost.
- The A2V track stays in the bean, where `scripts/check_docs_layout.py` already checks it. The description names the
  bean.
- PRs opened by Dependabot pass. PRs created before 2026-12-30 get warnings.

## Why

A project that upgrades needs to know whether its tables will be rebuilt or its registry changes. Asking for it on
every PR is cheaper than finding out later. The check reads only text, runs on a bare Python, and costs nothing: the
repository is public, and GitHub does not charge standard runners for public repositories.

## Alternatives

- Only a template. Nothing stops a PR that deletes it.
- A ready-made action for titles. It is one regular expression, not worth a third-party action that reads our PRs.
- Copy the A2V table and the product approval table into the description. The table would live in two places that can
  disagree, and decisions here already have a file that names who made them.
- Skip the job for Dependabot. A skipped job counts as passed on GitHub, so the result is the same, but a job that
  always runs is easier to reason about when the check is required.

## Impact

Every new PR needs the title format and the filled sections. The check blocks a merge only after an admin makes it
required (`docs/conventions/pull_requests.md`). A PR can change the script that judges it, so a reviewer must look at
changes to that file. Revisit if people fill sections with empty words just to pass.

## Who

Developer: Yuri Olive asked for it ("vamos forçar pr title e description como o dbt no dbt virtual", 2026-12-29, relayed
by the session that coordinates this work). The title types, the section list and the cutoff date were chosen by
Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219) and wait for the owner's review of the PR.
