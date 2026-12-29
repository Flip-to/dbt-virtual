"""PreToolUse hook: stop `gh pr create` when the title or the body would fail the `PR description` check.

Early feedback only; CI is the gate. It lets the command pass whenever it cannot read it with certainty: a body
from a heredoc, a variable or a substitution, a file that is not there yet, another repository. To skip it, put
ALLOW_PR_CREATE=1 in front of the command. How to turn it on: docs/conventions/pull_requests.md.
"""

from __future__ import annotations

import json
import re
import shlex
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import check_pr_description as check

UNREADABLE = re.compile(r"<<|[$`]")
SEPARATORS = set(";&|\n")


def flag(args: list[str], long: str, short: str) -> str | None:
    """Last value of `--long v`, `--long=v` or `-s v`, as gh reads it."""
    value = None
    for i, arg in enumerate(args):
        if arg in (long, short) and i + 1 < len(args):
            value = args[i + 1]
        elif arg.startswith(f"{long}="):
            value = arg.split("=", 1)[1]
    return value


def create_args(command: str) -> list[str] | None:
    """The arguments of the line's `gh pr create`, or None when there is none to check."""
    # A new line outside quotes ends the command; one inside quotes is part of the body.
    lexer = shlex.shlex(command.replace("\\\n", " "), posix=True, punctuation_chars=";&|\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    tokens = list(lexer)
    for i in range(len(tokens) - 2):
        if tokens[i] == "gh" and tokens[i + 1] == "pr" and tokens[i + 2] in ("create", "new"):
            before = tokens[:i]
            if "ALLOW_PR_CREATE=1" in before:
                return None
            end = next((j for j in range(i, len(tokens)) if tokens[j] and set(tokens[j]) <= SEPARATORS), len(tokens))
            return tokens[i + 3 : end]
    return None


def body_path(raw: str, cwd: str) -> Path:
    drive = re.match(r"^/([A-Za-z])/(.*)", raw)  # Git Bash writes C:/x as /c/x
    path = Path(f"{drive.group(1)}:/{drive.group(2)}") if drive and sys.platform == "win32" else Path(raw)
    return path.expanduser() if path.is_absolute() or raw.startswith("~") else Path(cwd) / path


def decide(command: str, cwd: str) -> str | None:
    """The reason to stop the command, or None to let it run."""
    if UNREADABLE.search(command):
        return None
    args = create_args(command)
    if args is None:
        return None
    repo = flag(args, "--repo", "-R")
    if repo and not repo.lower().endswith("flip-to/dbt-virtual"):
        return None
    title, body, file = flag(args, "--title", "-t"), flag(args, "--body", "-b"), flag(args, "--body-file", "-F")
    if file:
        path = body_path(file, cwd)
        body = path.read_text(encoding="utf-8") if path.is_file() else None
    problems = check.title_problems(title) if title is not None else []
    if body is not None:
        problems += check.body_problems(body, repo=None)  # the bean may be in another worktree: CI looks it up
    if not problems:
        return None
    return (
        "The PR would fail its `PR description` check:\n"
        + "\n".join(f"- {p}" for p in problems)
        + "\nTemplate: .github/pull_request_template.md. To skip this check, put ALLOW_PR_CREATE=1 in front."
    )


def main() -> int:
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        reason = decide(data["tool_input"]["command"], data.get("cwd") or str(ROOT))
    except Exception:  # noqa: BLE001 - early feedback must never break a session
        return 0
    if reason:
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": reason,
                    }
                }
            )
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
