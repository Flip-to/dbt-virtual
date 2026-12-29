---
# dbt-virtual-0060
title: 'CI checks the title and the description of every pull request'
status: completed
type: task
created_at: 2026-12-29T00:00:00Z
updated_at: 2026-12-29T00:00:00Z
---

A PR template, `scripts/check_pr_description.py`, the CI job `PR description` and an optional hook for `gh pr create`.
Convention: `docs/conventions/pull_requests.md`. The check becomes a gate only when an admin makes it required.

## A2V track

| Step | Who | Why | Evidence | When |
|---|---|---|---|---|
| Asked | Developer: Yuri Olive | PR titles and descriptions follow no format | chat request, relayed by the parent session | 2026-12-29 |
| Built | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | the downstream project's check, without its warehouse sections, plus a title rule; the owner's review of the details is pending | Flip-to/dbt-virtual#57 | 2026-12-29 |
| Proven | CI | good and bad titles and descriptions, crafted input, the hook's decisions; the job itself ran on this PR | L2: `tests/test_check_pr_description.py`; the `PR description` job on Flip-to/dbt-virtual#57 | 2026-12-29 |
| Reviewed | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | three review rounds, the last with no blocking finding; no second person read it | the answering comment on Flip-to/dbt-virtual#57 | 2026-12-29 |
| Shipped | Agent: Claude (session 063ef052-160e-4993-bb03-b089ee12c219), approved by Yuri Olive | asked to merge once the review loop converged | merge of Flip-to/dbt-virtual#57 | 2026-12-29 |
| Verified | pending | | pending: the job on the first PR opened after the merge, and on the next Dependabot PR | |
