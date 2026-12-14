"""Open or comment on one issue for a failed Chat CI run on main.

The decision is kept pure and offline: callers pass the already-read open
issues, and this module chooses create versus comment for the exact title.
The workflow supplies the trusted script revision, commit SHA and run URL.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from typing import Any, Callable, Iterable

SHA_RE = re.compile(r"\A[0-9a-f]{40}\Z")
ISSUE_TITLE_PREFIX = "[CI] Chat main failure"


def issue_title(head_sha: str) -> str:
    if not SHA_RE.fullmatch(head_sha or ""):
        raise ValueError("invalid commit SHA")
    return f"{ISSUE_TITLE_PREFIX} {head_sha}"


def notification_body(head_sha: str, run_url: str) -> str:
    """Return only the commit SHA and failed-run link required by the alert."""
    issue_title(head_sha)
    if not run_url or not run_url.startswith("https://"):
        raise ValueError("invalid failed-run URL")
    return f"Commit: {head_sha}\nFailed run: {run_url}\n"


def find_existing_issue(issues: Iterable[Any], title: str) -> int | None:
    for item in issues or ():
        if isinstance(item, dict) and item.get("title") == title:
            number = item.get("number")
            if isinstance(number, int) and number > 0:
                return number
    return None


def decide_action(
    head_sha: str,
    run_url: str,
    issues: Iterable[Any],
) -> dict[str, Any]:
    title = issue_title(head_sha)
    body = notification_body(head_sha, run_url)
    existing_number = find_existing_issue(issues, title)
    if existing_number is not None:
        return {
            "action": "comment",
            "number": existing_number,
            "title": title,
            "body": body,
        }
    return {"action": "create", "number": None, "title": title, "body": body}


def _run_gh(args: list[str], *, runner: Callable[..., Any], input_text: str | None = None):
    result = runner(
        args,
        input=input_text,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(f"gh command failed: {detail[:300]}")
    return result


def evaluate(
    *,
    head_sha: str,
    run_url: str,
    repo: str = "",
    runner: Callable[..., Any] = subprocess.run,
) -> tuple[int, list[str]]:
    title = issue_title(head_sha)
    body = notification_body(head_sha, run_url)
    command = [
        "gh",
        "issue",
        "list",
        "--state",
        "open",
        "--search",
        f'"{head_sha}" in:title',
        "--limit",
        "100",
        "--json",
        "number,title",
    ]
    if repo:
        command[3:3] = ["--repo", repo]
    listed = _run_gh(command, runner=runner)
    try:
        issues = json.loads(listed.stdout or "[]")
    except ValueError as exc:
        raise RuntimeError("gh issue list returned invalid JSON") from exc
    if not isinstance(issues, list):
        raise RuntimeError("gh issue list returned an unexpected payload")

    decision = decide_action(head_sha, run_url, issues)
    if decision["action"] == "comment":
        _run_gh(
            ["gh", "issue", "comment", str(decision["number"]), "--body-file", "-"],
            runner=runner,
            input_text=decision["body"],
        )
        return 0, [f"CHAT_MAIN_FAILURE_ISSUE=COMMENTED number={decision['number']}"]

    create = ["gh", "issue", "create", "--title", title, "--body-file", "-"]
    if repo:
        create[3:3] = ["--repo", repo]
    _run_gh(create, runner=runner, input_text=body)
    return 0, ["CHAT_MAIN_FAILURE_ISSUE=CREATED"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--head-sha", required=True)
    parser.add_argument("--run-url", required=True)
    args = parser.parse_args(argv)
    try:
        status, lines = evaluate(
            head_sha=args.head_sha.strip(),
            run_url=args.run_url.strip(),
            repo=os.environ.get("GITHUB_REPOSITORY", ""),
        )
    except (RuntimeError, ValueError) as exc:
        print("CHAT_MAIN_FAILURE_ISSUE=FAIL", file=sys.stderr)
        print(f"CHAT_MAIN_FAILURE_ISSUE_REASON={exc}", file=sys.stderr)
        return 1
    for line in lines:
        print(line)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
