"""CI guard: the PR title follows the convention and the description answers the template.

Title: `<type>(<scope>): <subject>`, or the `Revert "..."` title GitHub writes.
Description (.github/pull_request_template.md):

1. Every required section is present and has content once comments and empty bullets are removed.
2. "Ticket" names a bean that exists in .beans/ (others may be mentioned too), or says "None: <reason>".
3. "Side effects" answers its four lines, or says "None: <reason>".

Pull requests opened by Dependabot pass: nobody writes their title or body. Pull requests created before
ENFORCED_FROM only get warnings. It does not check whether what the description says is true.

    uv run python scripts/check_pr_description.py --title "fix(promote): ..." --body-file body.md

CI passes PR_TITLE, PR_BODY, PR_AUTHOR and PR_CREATED_AT. The text comes from the environment because anyone
can write a PR title: it must never be pasted into a shell line. Standard library only.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

ENFORCED_FROM = "2026-12-30"  # by creation date (UTC): earlier PRs were written before the template existed
BOT_AUTHORS = {"dependabot[bot]"}  # a person's login cannot hold brackets

TYPES = ("feat", "fix", "docs", "ci", "test", "refactor", "perf", "build", "chore", "revert", "release")
TITLE_RE = re.compile(rf"^(?:{'|'.join(TYPES)})(?:\([a-z0-9][a-z0-9 _./,-]*\))?!?: \S")
REVERT_RE = re.compile(r'^Revert ".+"$')

REQUIRED_SECTIONS = (
    "Summary",
    "Ticket",
    "Mechanism",
    "Specs and decisions",
    "Changes",
    "Side effects",
    "Blast radius",
    "Test plan",
)
SIDE_EFFECT_FIELDS = ("Breaking change", "Fingerprints", "Registry", "Warehouse cost")

COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
HEADING_RE = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*?)[ \t#]*$")
FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
# A bullet with nothing after it, or with only a label ("- Added:"): the template's own text.
EMPTY_LINE_RE = re.compile(r"^\s*(?:[-*]\s*)?(?:\[[ xX]\]\s*)?(?:\*\*[^*]+:\*\*|[A-Z][\w ]*:)?\s*$")
# "None", "None: why", "None. Why", "None (why)", but not "None of the models ...".
NONE_RE = re.compile(r"^\W*none\b(?:\s*$|\s*[^\w\s]+(.*))", re.IGNORECASE | re.DOTALL)
PLACEHOLDER_RE = re.compile(r"<[^<>\n]*>")
BEAN_RE = re.compile(r"\bdbt-virtual-\d{4}\b")


def normalize(heading: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", heading.lower()).strip()


def sections(body: str) -> dict[str, str]:
    """Heading -> its text, sub-headings included. The first heading of a name wins; `#` in a code block is text."""
    lines = COMMENT_RE.sub("", body.replace("\r\n", "\n")).split("\n")
    headings: list[tuple[int, int, str]] = []  # line, level, name
    fence = ""
    for i, line in enumerate(lines):
        mark = FENCE_RE.match(line)
        if fence:
            if mark and mark.group(1).startswith(fence):
                fence = ""
        elif mark:
            fence = mark.group(1)
        elif m := HEADING_RE.match(line):
            headings.append((i, len(m.group(1)), normalize(m.group(2))))
    found: dict[str, str] = {}
    for n, (start, level, name) in enumerate(headings):
        end = next((i for i, other, _ in headings[n + 1 :] if other <= level), len(lines))
        found.setdefault(name, "\n".join(lines[start + 1 : end]))
    return found


def content(text: str) -> str:
    """The text without the lines the template already had."""
    return "\n".join(line for line in text.split("\n") if not EMPTY_LINE_RE.match(line)).strip()


def none_reason(text: str) -> str | None:
    """The reason of "None: <reason>" ("" when there is none), or None when the text does not start with None."""
    m = NONE_RE.match(text)
    return PLACEHOLDER_RE.sub("", m.group(1) or "").strip() if m else None


def title_problems(title: str) -> list[str]:
    if TITLE_RE.match(title) or REVERT_RE.match(title):
        return []
    return [f"title must be `<type>(<scope>): <subject>`, the scope optional and in lower case; types: {', '.join(TYPES)}"]


def ticket_problems(text: str, repo: Path | None) -> list[str]:
    beans = BEAN_RE.findall(text)
    if not beans:
        return [] if none_reason(text) else ['## Ticket: name the bean (`dbt-virtual-NNNN`), or write "None: <reason>"']
    if repo is None or any(next((repo / ".beans").glob(f"**/{bean}--*.md"), None) for bean in beans):
        return []
    return [f"## Ticket: no file in .beans/ on this branch for {', '.join(dict.fromkeys(beans))}"]


def side_effect_problems(text: str) -> list[str]:
    reason = none_reason(text)
    if reason is not None:
        return [] if reason else ['## Side effects: None needs a reason ("None: <reason>")']
    out = []
    for field in SIDE_EFFECT_FIELDS:
        m = re.search(rf"^[^\w\n]*{field}[^\w\n]*(.*)$", text, re.IGNORECASE | re.MULTILINE)
        if not m or not m.group(1).strip():
            out.append(f'## Side effects: answer "{field}", or write "None: <reason>" for the whole section')
    return out


def body_problems(body: str, repo: Path | None = REPO) -> list[str]:
    """`repo` is the checkout whose .beans/ holds the PR's bean; None skips that lookup."""
    if not body.strip():
        return ["the description is empty: fill in .github/pull_request_template.md"]
    found = {name: content(text) for name, text in sections(body).items()}
    out = []
    for name in REQUIRED_SECTIONS:
        text = found.get(normalize(name))
        if text is None:
            out.append(f"missing section: ## {name}")
        elif not text:
            # Side effects with only unanswered labels lands here too.
            out.append(f"section is empty or still the template: ## {name}")
        elif name == "Ticket":
            out += ticket_problems(text, repo)
        elif name == "Side effects":
            out += side_effect_problems(text)
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--title", default=os.environ.get("PR_TITLE", ""))
    parser.add_argument("--body-file", type=Path, help="file with the description (default: the PR_BODY variable)")
    args = parser.parse_args()

    author = os.environ.get("PR_AUTHOR", "")
    if author in BOT_AUTHORS:
        print(f"PR description check: skipped, opened by {author}")
        return 0

    body = args.body_file.read_text(encoding="utf-8") if args.body_file else os.environ.get("PR_BODY", "")
    problems = title_problems(args.title) + body_problems(body)
    if not problems:
        print("PR description check: OK")
        return 0

    created = os.environ.get("PR_CREATED_AT", "")[:10]
    advisory = bool(created) and created < ENFORCED_FROM
    print(f"PR description check: {len(problems)} problem(s)")
    for problem in problems:
        print(f"  {'WARN' if advisory else 'ERROR'}: {problem}")
    if advisory:
        print(f"This PR was created on {created}, before {ENFORCED_FROM}: these are warnings only.")
        return 0
    print("The template is .github/pull_request_template.md; the rules are in docs/conventions/pull_requests.md.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
