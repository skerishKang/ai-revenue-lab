"""Reject a new Chat migration number that is already reserved.

The checks are deliberately read-only. A number collides when the same leading
three digits already exist on ``main`` or in a file added by another open pull
request. This module owns the classification; the workflow supplies the token
and invokes the command only for pull requests.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import PurePosixPath
import re
import sys
import urllib.error
import urllib.request
from typing import Any, Callable, Iterable

MIGRATIONS_DIR = "apps/padiem-chat/migrations"
MIGRATION_RE = re.compile(r"\A(\d{3})[a-z]?_[A-Za-z0-9._-]+\.sql\Z")
LINK_NEXT_RE = re.compile(r'<([^>]+)>;\s*rel="next"')
API_TIMEOUT_SECONDS = 20
USER_AGENT = "padiem-migration-number-collision-guard/1.0"


def migration_number(path: object) -> str | None:
    """Return the three-digit migration number for a repository path."""
    if not isinstance(path, str) or not path:
        return None
    parts = PurePosixPath(path).parts
    if len(parts) != 4 or "/".join(parts[:3]) != MIGRATIONS_DIR:
        return None
    match = MIGRATION_RE.match(parts[3])
    return match.group(1) if match else None


def added_migrations(files: Iterable[Any]) -> dict[str, list[str]]:
    """Map numbers added by one pull request to their migration paths."""
    result: dict[str, list[str]] = {}
    for item in files or ():
        if not isinstance(item, dict) or item.get("status") != "added":
            continue
        path = item.get("filename")
        number = migration_number(path)
        if number and isinstance(path, str):
            result.setdefault(number, []).append(path)
    return {number: sorted(paths) for number, paths in sorted(result.items())}


def _paths_by_number(paths: Iterable[Any]) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for item in paths or ():
        path = item.get("path") or item.get("filename") if isinstance(item, dict) else item
        number = migration_number(path)
        if number and isinstance(path, str):
            result.setdefault(number, []).append(path)
    return {number: sorted(values) for number, values in sorted(result.items())}


def find_collisions(
    current_files: Iterable[Any],
    main_files: Iterable[Any],
    other_pr_files: dict[int, Iterable[Any]],
    *,
    current_pr_number: int,
) -> list[dict[str, Any]]:
    """Return every main or other-PR number collision for added migrations."""
    added = added_migrations(current_files)
    if not added:
        return []

    collisions: list[dict[str, Any]] = []
    main_by_number = _paths_by_number(main_files)
    other_by_number = {
        number: _paths_by_number(files)
        for number, files in sorted((other_pr_files or {}).items())
        if number != current_pr_number
    }

    for number, current_paths in added.items():
        for current_path in current_paths:
            for existing_path in main_by_number.get(number, []):
                collisions.append(
                    {
                        "number": number,
                        "kind": "main",
                        "pr_number": None,
                        "filename": current_path,
                        "existing_filename": existing_path,
                    }
                )
            for pr_number, by_number in other_by_number.items():
                for existing_path in by_number.get(number, []):
                    collisions.append(
                        {
                            "number": number,
                            "kind": "pull_request",
                            "pr_number": pr_number,
                            "filename": current_path,
                            "existing_filename": existing_path,
                        }
                    )

    return sorted(
        collisions,
        key=lambda item: (
            item["number"],
            item["kind"],
            item["pr_number"] or 0,
            item["filename"],
            item["existing_filename"],
        ),
    )


def format_collisions(collisions: Iterable[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for item in collisions:
        if item["kind"] == "main":
            source = f"main ({item['existing_filename']})"
        else:
            source = f"PR #{item['pr_number']} ({item['existing_filename']})"
        lines.append(
            f"Migration number {item['number']} collides with {source}: {item['filename']}"
        )
    return lines


def _next_url(headers: Any) -> str | None:
    link = headers.get("Link", "") if headers is not None else ""
    match = LINK_NEXT_RE.search(link or "")
    return match.group(1) if match else None


def fetch_paginated(
    url: str,
    *,
    token: str,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> list[Any]:
    """Read every GitHub API page without following a redirect to another host."""
    if not token:
        raise RuntimeError("a read-only GitHub token is required")
    rows: list[Any] = []
    next_url: str | None = url
    while next_url:
        request = urllib.request.Request(
            next_url,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "User-Agent": USER_AGENT,
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        try:
            with opener(request, timeout=API_TIMEOUT_SECONDS) as response:
                payload = json.loads(response.read().decode("utf-8"))
                following = _next_url(response.headers)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise RuntimeError(f"GitHub API read failed: {type(exc).__name__}") from exc
        if isinstance(payload, list):
            rows.extend(payload)
        elif isinstance(payload, dict):
            rows.append(payload)
        else:
            raise RuntimeError("GitHub API returned an unexpected payload")
        next_url = following
    return rows


def _api_url(api: str, path: str) -> str:
    return f"{api.rstrip('/')}/{path.lstrip('/')}"


def evaluate(
    *,
    repo: str,
    token: str,
    api: str,
    current_pr_number: int,
    fetch: Callable[[str], list[Any]],
) -> tuple[int, list[str]]:
    """Fetch the three read-only inventories and classify the current PR."""
    if not repo or not current_pr_number:
        raise RuntimeError("repository and current PR number are required")

    repo_path = f"repos/{repo}"
    current_files = fetch(
        _api_url(api, f"{repo_path}/pulls/{current_pr_number}/files?per_page=100")
    )
    if not added_migrations(current_files):
        return 0, ["MIGRATION_NUMBER_COLLISION=PASS reason=no_new_migrations"]

    main_files = fetch(
        _api_url(api, f"{repo_path}/contents/{MIGRATIONS_DIR}?ref=main")
    )
    open_prs = fetch(_api_url(api, f"{repo_path}/pulls?state=open&per_page=100"))
    other_files: dict[int, list[Any]] = {}
    for item in open_prs:
        if not isinstance(item, dict):
            continue
        number = item.get("number")
        if not isinstance(number, int) or number == current_pr_number:
            continue
        other_files[number] = fetch(
            _api_url(api, f"{repo_path}/pulls/{number}/files?per_page=100")
        )

    collisions = find_collisions(
        current_files,
        main_files,
        other_files,
        current_pr_number=current_pr_number,
    )
    if collisions:
        return 1, ["MIGRATION_NUMBER_COLLISION=FAIL", *format_collisions(collisions)]
    return 0, ["MIGRATION_NUMBER_COLLISION=PASS reason=no_collision"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pr", type=int, required=True, help="current pull request number")
    args = parser.parse_args(argv)

    repo = os.environ.get("GITHUB_REPOSITORY", "")
    token = os.environ.get("GITHUB_TOKEN", "") or os.environ.get("GH_TOKEN", "")
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    try:
        status, lines = evaluate(
            repo=repo,
            token=token,
            api=api,
            current_pr_number=args.pr,
            fetch=lambda url: fetch_paginated(url, token=token),
        )
    except RuntimeError as exc:
        print("MIGRATION_NUMBER_COLLISION=FAIL", file=sys.stderr)
        print(f"MIGRATION_NUMBER_COLLISION_REASON={exc}", file=sys.stderr)
        return 1

    stream = sys.stderr if status else sys.stdout
    for line in lines:
        print(line, file=stream)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
