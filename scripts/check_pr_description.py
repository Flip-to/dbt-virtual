"""CI guard: the PR title follows the convention and the description answers the template.

Title: `<type>(<scope>): <subject>`, or the `Revert "..."` title GitHub writes.
Description (.github/pull_request_template.md):

1. Every required section is present and says something besides the template's own text.
2. "Ticket" names a bean that exists in .beans/. Others may be mentioned too.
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
# The field as a label: after any bullet, number or checkbox; up to three more words when a colon follows them; and
# before closing bold, punctuation or the line's end. "Fingerprints change for every model" is a sentence, not a label.
SIDE_EFFECT_RE = re.compile(
    rf"^[^\w\n]*(?:(?:\d+[.)]|\[[xX]\])[^\w\n]*)?({'|'.join(SIDE_EFFECT_FIELDS)})s?"
    r"(?:\]\([^)\n]*\)|(?: [\w-]{1,40}){1,3}(?=[*_`]*:))?"
    r"(?=\*\*|__|[ *_`]*(?:[:|(?.=\u2192\u2013\u2014-]|$))",
    re.IGNORECASE | re.MULTILINE,
)

HEADING_RE = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*)$")
# An opening fence, also on a bullet line. "```x```" on one line is inline code, not a fence.
FENCE_RE = re.compile(r"^\s*(?:(?:[-*+]|\d+[.)])\s+)*(`{3,}(?=[^`]*$)|~{3,})")
CODE_OR_COMMENT_RE = re.compile(r"(?<!`)(`+)(?!`).+?(?<!`)\1(?!`)|<!--")
BULLET_RE = re.compile(r"^(?:[-*+]|\d+[.)])(?:\s|$)(?:\s*\[[ xX]\])?")
LABEL_RE = re.compile(r"^[A-Z][\w ]*:$")
# "None", "None: why", "None. Why", "None (why)", but not "None of the models ...".
NONE_RE = re.compile(r"^\W*none\b(?:\s*$|\s*[^\w\s]+(.*))", re.IGNORECASE | re.DOTALL)
PLACEHOLDER_RE = re.compile(r"<[^<>\n]*>")
BEAN_RE = re.compile(r"\bdbt-virtual-\d{4}\b")


def normalize(heading: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", heading.lower()).strip()


def visible_lines(body: str) -> list[tuple[str, bool]]:
    """(line, is it in a code block) as GitHub shows them: comments are gone, but not the ones quoted in code."""
    out: list[tuple[str, bool]] = []
    fence, in_comment = "", False
    for line in body.replace("\r\n", "\n").split("\n"):
        if fence:
            closing = line.strip()
            if closing.startswith(fence) and not closing.strip(fence[0]):
                fence = ""
            out.append((line, True))
            continue
        if not in_comment and (m := FENCE_RE.match(line)):
            fence = m.group(1)
            out.append((line, True))
            continue
        shown, pos = "", 0
        while pos < len(line):
            if in_comment:
                end = line.find("-->", pos)
                if end < 0:
                    break
                in_comment, pos = False, end + 3
                continue
            m = CODE_OR_COMMENT_RE.search(line, pos)
            if m is None:
                shown += line[pos:]
                break
            in_comment = m.group() == "<!--"
            shown += line[pos : m.start() if in_comment else m.end()]
            pos = m.end()
        out.append((shown, False))
    return out


def sections(body: str) -> dict[str, str]:
    """Heading -> its text, sub-headings included. The first heading of a name wins; `#` in a code block is text."""
    lines = visible_lines(body)
    headings = [
        (i, len(m.group(1)), normalize(m.group(2)))
        for i, (line, code) in enumerate(lines)
        if not code and (m := HEADING_RE.match(line))
    ]
    found: dict[str, str] = {}
    for n, (start, level, name) in enumerate(headings):
        end = next((i for i, other, _ in headings[n + 1 :] if other <= level), len(lines))
        found.setdefault(name, "\n".join(line for line, _ in lines[start + 1 : end]))
    return found


def says_something(line: str) -> bool:
    """False for what a template or an empty section holds: a rule, a bare bullet, a sub-heading, a label with no answer."""
    text = BULLET_RE.sub("", line.strip()).replace("*", "").strip()
    return bool(re.search(r"\w", text)) and not LABEL_RE.match(text) and not HEADING_RE.match(line)


def content(text: str) -> str:
    return "\n".join(line for line in text.split("\n") if says_something(line)).strip()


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
        return ["## Ticket: name the bean this PR carries (`dbt-virtual-NNNN`, a file in .beans/)"]
    if repo is None or any(next((repo / ".beans").glob(f"**/{bean}--*.md"), None) for bean in beans):
        return []
    return [f"## Ticket: no file in .beans/ on this branch for {', '.join(dict.fromkeys(beans))}"]


def indent(line: str) -> int:
    return len(line) - len(line.lstrip(" \t"))


def side_effect_problems(text: str) -> list[str]:
    labels = list(SIDE_EFFECT_RE.finditer(text))
    # A field named on a line deeper than the first label is part of an answer: a nested bullet or a wrapped line.
    labels = [m for m in labels if indent(m.group()) <= indent(labels[0].group())]
    reason = none_reason(content(text[: labels[0].start()] if labels else text))
    if reason:
        return []
    answered = set()
    for i, m in enumerate(labels):  # an answer runs to the next label, so it can be a list or a paragraph
        end = labels[i + 1].start() if i + 1 < len(labels) else len(text)
        if re.search(r"\w", text[m.end() : end]):
            answered.add(m.group(1).lower())
    if reason == "" and len(answered) < len(SIDE_EFFECT_FIELDS):
        return ['## Side effects: None needs a reason ("None: <reason>")']
    return [
        f'## Side effects: answer "{field}", or write "None: <reason>" for the whole section'
        for field in SIDE_EFFECT_FIELDS
        if field.lower() not in answered
    ]


def body_problems(body: str, repo: Path | None = REPO) -> list[str]:
    """`repo` is the checkout whose .beans/ holds the PR's bean; None skips that lookup."""
    if not body.strip():
        return ["the description is empty: fill in .github/pull_request_template.md"]
    found = sections(body)
    out = []
    for name in REQUIRED_SECTIONS:
        text = found.get(normalize(name))
        if text is None:
            out.append(f"missing section: ## {name}")
        elif not content(text):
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
