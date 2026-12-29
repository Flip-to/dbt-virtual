from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

from scripts import check_pr_description as check

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "check_pr_description.py"
HOOK = REPO / ".claude" / "hooks" / "pr_create_check.py"
TEMPLATE = (REPO / ".github" / "pull_request_template.md").read_text(encoding="utf-8")
TITLE = "fix(promote): refuse a table with missing days"

BODY = """## Summary
Promote refuses a table that misses days.

## Ticket
dbt-virtual-0001

## Mechanism
`_env_views` never read the days.

## Specs and decisions
- None.

## Changes
### Macros
- `virtual_promote` reads `_intervals`.

## Side effects
- **Breaking change:** no
- **Fingerprints:** unchanged
- **Registry:** a new table, `_intervals`
- **Warehouse cost:** one more SELECT per promote, not measured

## Blast radius
- `promote` on every adapter.

## Test plan
- Added: `test_promote_missing_days`
- Fails without the change: yes, run on 2026-12-29
"""


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / ".beans").mkdir()
    (tmp_path / ".beans" / "dbt-virtual-0001--x.md").write_text("x", encoding="utf-8")
    return tmp_path


def replace_section(name: str, text: str) -> str:
    head, rest = BODY.split(f"## {name}\n", 1)
    _, sep, tail = rest.partition("\n## ")
    return f"{head}## {name}\n{text}\n{sep}{tail}"


@pytest.mark.parametrize(
    "title",
    [
        TITLE,
        "feat: limit virtualization to a list of materializations",
        "feat(cli)!: plan needs a target",
        "ci: run the emulator jobs in parallel",
        "release: 0.2.4",
        'Revert "feat: limit virtualization"',
    ],
)
def test_good_titles(title: str) -> None:
    assert check.title_problems(title) == []


@pytest.mark.parametrize(
    "title",
    ["", "Release 0.2.3", "Fix: capital type", "fix:no space", "fix(): empty scope", "fix(promote):  ", "feature: x", "fix(promote) x"],
)
def test_bad_titles(title: str) -> None:
    assert len(check.title_problems(title)) == 1


def test_a_filled_description_passes(repo: Path) -> None:
    assert check.body_problems(BODY, repo) == []
    assert check.body_problems(BODY.replace("\n", "\r\n"), repo) == []  # GitHub stores CRLF


def test_the_untouched_template_fails_every_required_section(repo: Path) -> None:
    found = check.body_problems(TEMPLATE, repo)
    assert found == [f"section is empty or still the template: ## {name}" for name in check.REQUIRED_SECTIONS]


@pytest.mark.parametrize("name", check.REQUIRED_SECTIONS)
def test_each_required_section_is_required(name: str, repo: Path) -> None:
    assert check.body_problems(BODY.replace(f"## {name}\n", "## Other\n"), repo) == [f"missing section: ## {name}"]
    assert any(f"## {name}" in p for p in check.body_problems(replace_section(name, "<!-- todo -->\n-\n"), repo))


def test_an_empty_description_fails(repo: Path) -> None:
    assert len(check.body_problems(" \n", repo)) == 1


def test_a_hash_in_a_code_block_is_not_a_heading(repo: Path) -> None:
    text = "```bash\n## Side effects\nuv run pytest\n```\n"
    assert check.body_problems(BODY.replace("## Side effects\n", f"{text}\n## Side effects\n"), repo) == []


@pytest.mark.parametrize(
    "text",
    [
        "```uv run pytest```",
        "- ```bash\n  uv run pytest\n  ```",
        "~~~\n```\nuv run pytest\n~~~",
        "The regex `<!--` opens a comment.",
        "<!-- a comment\n```\nwith a fence -->\nIt reads the days.",
    ],
)
def test_markdown_that_must_not_hide_later_sections(text: str, repo: Path) -> None:
    assert check.body_problems(replace_section("Mechanism", text), repo) == []


@pytest.mark.parametrize("text", ["---", "1.", "- [ ]", "***", "### Macros", "- Added:", "<!-- what changed -->"])
def test_a_section_that_says_nothing_is_empty(text: str, repo: Path) -> None:
    assert check.body_problems(replace_section("Summary", text), repo) == [
        "section is empty or still the template: ## Summary"
    ]


def test_an_unclosed_comment_hides_the_rest_as_on_github(repo: Path) -> None:
    assert "missing section: ## Ticket" in check.body_problems(replace_section("Summary", "<!-- what changed"), repo)


def test_a_long_crafted_body_is_read_in_linear_time(repo: Path) -> None:
    start = time.perf_counter()
    for line in ("# a" + " " * 60_000 + "x", "-" + " " * 60_000 + "x", "<!--" * 15_000, "x" + "`" * 60_000 + "x"):
        check.body_problems(f"## Summary\n{line}\n", repo)
    check.body_problems(f"## Side effects\nRegistry {'_' * 60_000}\n", repo)
    assert time.perf_counter() - start < 5  # the first version took about 25 s on one of these lines


@pytest.mark.parametrize(
    ("text", "ok"),
    [
        ("dbt-virtual-0001, follows dbt-virtual-9999", True),
        ("dbt-virtual-9999", False),
        ("None: a typo in the README", False),
        ("ABC-1234", False),
    ],
)
def test_ticket(text: str, ok: bool, repo: Path) -> None:
    assert (check.body_problems(replace_section("Ticket", text), repo) == []) is ok


@pytest.mark.parametrize(
    ("text", "ok"),
    [
        ("None: docs only.", True),
        ("- None (CI only)", True),
        ("None.", False),
        ("None: <reason>", False),
        ("None of the models change names.", False),
        ("- **Breaking change:** ?\n- **Fingerprints:** no\n- **Registry:** no\n- **Warehouse cost:** no", False),
        ("- **Breaking change:** no\n- **Fingerprints:** no\n- **Registry:** no", False),
        (
            "- **Breaking change:**\n  - `plan` needs a target\n  - `gc` too\n- **Fingerprints:** no\n- **Registry:** no\n- **Warehouse cost:** no",
            True,
        ),
        ("1. Breaking changes: no\n2. Fingerprints: no\n- [x] Registry: no\n- **Warehouse cost** - none", True),
        (
            "- **Breaking change:**\n  - Fingerprints change for every model\n- **Fingerprints:** all\n- **Registry:** no\n- **Warehouse cost:** no",
            True,
        ),
        ("- **Breaking change:**\n  - None.\n- **Fingerprints:**\n- **Registry:** no\n- **Warehouse cost:** no", False),
        ("None: docs only\n- **Breaking change:**\n- **Fingerprints:**", True),
        ("### Breaking change\nno\n### Fingerprints\nno\n### Registry\nno\n### Warehouse cost\nno", True),
        ("- **Breaking change:** no\n- **Fingerprints:**\n- **Registry:** no\n- **Warehouse cost:** no", False),
        ("- Breaking change: no\n- Fingerprints: no\n- Registry: no\n- Warehouse cost: 0 bytes", True),
        ("None.\n- Breaking change: no\n- Fingerprints: no\n- Registry: no\n- Warehouse cost: no", True),
        ("None.\n- Breaking change: no\n- Fingerprints: no", False),
        ("- **Breaking change** no\n- **Fingerprints changed:** no\n- [Registry](x): no\n- **Warehouse cost impact:** no", True),
        ("- **Breaking change?** No\n- Fingerprints. No\n- Registry = no\n- Warehouse cost \u2192 no", True),
        ("- **Breaking change:** no\n- **Fingerprints changed:**\n- **Registry:** no\n- **Warehouse cost:** no", False),
        ("- **Breaking change:**\n  - Registry columns added: `x`\n- **Fingerprints:** no\n- **Registry:** no\n- **Warehouse cost:** no", True),
        ("- **Breaking change:** rewrites the\n  registry: once\n- **Fingerprints:** no\n- **Registry:**\n- **Warehouse cost:** no", False),
        ("- **Breaking change to CLI:**\n  - None: x\n- **Fingerprints:**\n- **Registry:**\n- **Warehouse cost:**", False),
    ],
)
def test_side_effects(text: str, ok: bool, repo: Path) -> None:
    assert (check.body_problems(replace_section("Side effects", text), repo) == []) is ok


def run_script(**env: str) -> subprocess.CompletedProcess[str]:
    clean = {k: v for k, v in os.environ.items() if not k.startswith("PR_")}
    return subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True, check=False, env={**clean, **env})


def test_the_script_judges_the_title_and_the_body() -> None:
    body = BODY.replace("dbt-virtual-0001", "dbt-virtual-0060")
    assert run_script(PR_TITLE=TITLE, PR_BODY=body, PR_AUTHOR="someone").returncode == 0
    assert run_script(PR_TITLE="Refuse it", PR_BODY=body, PR_AUTHOR="someone").returncode == 1
    assert run_script(PR_TITLE=TITLE, PR_BODY="", PR_AUTHOR="someone").returncode == 1


def test_a_dependabot_pull_request_passes() -> None:
    bump = {"PR_TITLE": "Bump sqlparse from 0.6.0 to 0.6.1", "PR_BODY": "Bumps sqlparse."}
    assert run_script(**bump, PR_AUTHOR="dependabot[bot]").returncode == 0
    assert run_script(**bump, PR_AUTHOR="dependabot").returncode == 1  # a person may hold a similar login


def test_a_pull_request_from_before_the_rule_only_warns() -> None:
    old = run_script(PR_TITLE="Old", PR_BODY="", PR_AUTHOR="someone", PR_CREATED_AT="2026-12-29T23:59:59Z")
    assert old.returncode == 0 and "WARN" in old.stdout
    new = run_script(PR_TITLE="New", PR_BODY="", PR_AUTHOR="someone", PR_CREATED_AT=f"{check.ENFORCED_FROM}T00:00:00Z")
    assert new.returncode == 1 and "ERROR" in new.stdout


def test_the_workflow_reruns_on_edits_and_always_reports() -> None:
    path = REPO / ".github" / "workflows" / "pr-description.yml"
    workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
    on = workflow[True]  # YAML 1.1 reads the key `on` as a boolean
    assert set(on) == {"pull_request"}
    assert {"opened", "reopened", "synchronize", "edited"} <= set(on["pull_request"]["types"])
    assert set(workflow["jobs"]) == {"pr-description"}
    job = workflow["jobs"]["pr-description"]
    assert job["name"] == "PR description"  # the name a required check is configured with
    assert "if" not in job  # a skipped job would count as passed
    step = job["steps"][-1]
    assert set(step["env"]) == {"PR_TITLE", "PR_BODY", "PR_AUTHOR", "PR_CREATED_AT"}
    assert "${{" not in step["run"]


@pytest.fixture(scope="module")
def hook():
    spec = importlib.util.spec_from_file_location("pr_create_check", HOOK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """A folder the hook takes for a checkout of this repository."""
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "check_pr_description.py").write_text("", encoding="utf-8")
    return tmp_path


def test_hook_stops_a_bad_title_and_a_bad_body(hook, checkout: Path) -> None:
    (checkout / "good.md").write_text(BODY, encoding="utf-8")
    (checkout / "bad.md").write_text(TEMPLATE, encoding="utf-8")
    good = f'gh pr create --draft --title "{TITLE}" --body-file good.md'
    assert hook.decide(good, str(checkout)) is None
    assert hook.decide(f"git push && {good} | tail -1", str(checkout)) is None
    assert hook.decide(f"git push\ngh pr create \\\n  -t '{TITLE}' -F good.md\necho x", str(checkout)) is None
    assert "title must be" in hook.decide('git commit -m "a -> b" && gh pr create --title x', str(checkout))
    assert "title must be" in hook.decide(good.replace(TITLE, "Refuse it"), str(checkout))
    assert "## Summary" in hook.decide(good.replace("good.md", "bad.md"), str(checkout))
    assert "## Summary" in hook.decide(f'gh pr new --title="{TITLE}" --body "short"', str(checkout))


def test_hook_reads_a_body_of_several_lines(hook, checkout: Path) -> None:
    body = BODY.replace("`", "")
    assert hook.decide(f"gh pr create --title '{TITLE}' --body '{body}'", str(checkout)) is None


@pytest.mark.parametrize(
    "command",
    [
        "git status",
        "gh pr view 5",
        "echo 'gh pr create --title x'",
        "gh pr create",  # interactive
        "gh pr create --title 'x' --body \"$(cat body.md)\"",
        "gh pr create --title x --body-file - <<'EOF'\nhello\nEOF",
        f"gh pr create --title '{TITLE}' --body-file not_there.md",
        "gh pr create --repo Flip-to/other --title x",
        "GH_REPO=Flip-to/other gh pr create --title x",
        "cd ../other && gh pr create --title x",
        "cp new.md body.md && gh pr create --title x --body-file body.md",
        "git show HEAD:n.md > body.md && gh pr create --title x --body-file body.md",
        "git checkout other && gh pr create --title x",
        "git status>body.md && gh pr create --title x --body-file body.md",
        "ALLOW_PR_CREATE=1 gh pr create --title x",
        "$env:ALLOW_PR_CREATE=1; gh pr create --title x",
    ],
)
def test_hook_lets_through_what_it_cannot_or_should_not_judge(hook, command: str, checkout: Path) -> None:
    assert hook.decide(command, str(checkout)) is None


def test_hook_ignores_a_session_in_another_repository(hook, tmp_path: Path) -> None:
    assert hook.decide("gh pr create --title x", str(tmp_path)) is None


@pytest.mark.parametrize("stdin", ["", "[]", '{"tool_input": {"command": "gh pr create --title \'open"}}'])
def test_hook_never_fails_the_session(stdin: str) -> None:
    done = subprocess.run([sys.executable, str(HOOK)], input=stdin, capture_output=True, text=True, check=False)
    assert (done.returncode, done.stdout) == (0, "")


def test_hook_answers_in_the_format_claude_code_reads(checkout: Path) -> None:
    call = {"tool_name": "Bash", "cwd": str(checkout), "tool_input": {"command": "gh pr create --title x"}}
    done = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(call), capture_output=True, text=True, check=False)
    answer = json.loads(done.stdout)["hookSpecificOutput"]
    assert (answer["hookEventName"], answer["permissionDecision"]) == ("PreToolUse", "deny")
    assert "title must be" in answer["permissionDecisionReason"]
