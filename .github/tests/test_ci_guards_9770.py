"""#9770: migration-number reservations and main-failure issue routing."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / ".github/scripts"
D1_WORKFLOW = ROOT / ".github/workflows/b62-d1-migrate-gate.yml"
ALERT_WORKFLOW = ROOT / ".github/workflows/b62-chat-main-failure-issue.yml"


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


migration_guard = _load("migration_number_collision", "migration_number_collision.py")
failure_alert = _load("chat_main_failure_issue", "chat_main_failure_issue.py")

SHA = "a" * 40
RUN_URL = "https://example.invalid/actions/runs/123"
CURRENT = "apps/padiem-chat/migrations/171_new_feature.sql"


def _added(path: str) -> dict:
    return {"filename": path, "status": "added"}


def test_no_new_migration_passes_without_reading_other_pull_requests() -> None:
    calls: list[str] = []

    def fetch(url: str):
        calls.append(url)
        return [
            {"filename": CURRENT, "status": "modified"},
            _added("apps/padiem-chat/app/example.py"),
        ]

    status, lines = migration_guard.evaluate(
        repo="owner/repository",
        token="synthetic-read-token",
        api="https://api.example.invalid",
        current_pr_number=10,
        fetch=fetch,
    )

    assert status == 0
    assert lines == ["MIGRATION_NUMBER_COLLISION=PASS reason=no_new_migrations"]
    assert len(calls) == 1
    assert "/pulls/10/files" in calls[0]


def test_added_migration_without_a_collision_passes() -> None:
    collisions = migration_guard.find_collisions(
        [_added(CURRENT)],
        [_added("apps/padiem-chat/migrations/170_existing.sql")],
        {
            10: [_added(CURRENT)],
            11: [_added("apps/padiem-chat/migrations/172_other.sql")],
        },
        current_pr_number=10,
    )

    assert collisions == []
    assert migration_guard.find_collisions([], [], {}, current_pr_number=10) == []


def test_main_number_collision_names_the_existing_file() -> None:
    collisions = migration_guard.find_collisions(
        [_added(CURRENT)],
        [_added("apps/padiem-chat/migrations/171_already_on_main.sql")],
        {},
        current_pr_number=10,
    )

    assert migration_guard.format_collisions(collisions) == [
        f"Migration number 171 collides with main "
        f"(apps/padiem-chat/migrations/171_already_on_main.sql): {CURRENT}"
    ]


def test_other_open_pull_request_collision_names_number_and_file() -> None:
    collisions = migration_guard.find_collisions(
        [_added(CURRENT)],
        [],
        {123: [_added("apps/padiem-chat/migrations/171_other_feature.sql")]},
        current_pr_number=10,
    )

    assert migration_guard.format_collisions(collisions) == [
        f"Migration number 171 collides with PR #123 "
        f"(apps/padiem-chat/migrations/171_other_feature.sql): {CURRENT}"
    ]


def test_modified_migration_does_not_count_as_a_new_reservation() -> None:
    collisions = migration_guard.find_collisions(
        [{"filename": CURRENT, "status": "modified"}],
        [_added("apps/padiem-chat/migrations/171_already_on_main.sql")],
        {123: [_added("apps/padiem-chat/migrations/171_other_feature.sql")]},
        current_pr_number=10,
    )

    assert collisions == []


def test_failure_alert_creates_when_no_exact_title_issue_is_open() -> None:
    decision = failure_alert.decide_action(SHA, RUN_URL, [{"number": 4, "title": "other"}])

    assert decision["action"] == "create"
    assert decision["number"] is None
    assert decision["title"] == f"[CI] Chat main failure {SHA}"
    assert decision["body"] == f"Commit: {SHA}\nFailed run: {RUN_URL}\n"


def test_failure_alert_comments_when_the_exact_title_is_open() -> None:
    title = failure_alert.issue_title(SHA)
    decision = failure_alert.decide_action(
        SHA,
        RUN_URL,
        [
            {"number": 8, "title": "prefix " + title},
            {"number": 9, "title": title},
        ],
    )

    assert decision["action"] == "comment"
    assert decision["number"] == 9


def test_failure_alert_uses_comment_or_create_through_gh() -> None:
    calls: list[tuple[list[str], str | None]] = []

    def runner(args, **kwargs):
        calls.append((list(args), kwargs.get("input")))
        if args[1:3] == ["issue", "list"]:
            return SimpleNamespace(returncode=0, stdout='[{"number":9,"title":"' + failure_alert.issue_title(SHA) + '"}]', stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    status, lines = failure_alert.evaluate(
        head_sha=SHA,
        run_url=RUN_URL,
        repo="owner/repository",
        runner=runner,
    )

    assert status == 0
    assert lines == ["CHAT_MAIN_FAILURE_ISSUE=COMMENTED number=9"]
    assert calls[0][0][3:5] == ["--repo", "owner/repository"]
    assert calls[1][0][:4] == ["gh", "issue", "comment", "9"]
    assert calls[1][1] == f"Commit: {SHA}\nFailed run: {RUN_URL}\n"


def test_workflows_grant_only_the_reads_and_issue_write_each_guard_needs() -> None:
    d1 = D1_WORKFLOW.read_text(encoding="utf-8")
    alert = ALERT_WORKFLOW.read_text(encoding="utf-8")

    assert "pull-requests: read" in d1
    assert "pull-requests: write" not in d1
    assert "migration_number_collision.py --pr" in d1

    assert "workflows: [\"B62 Padiem Chat CI\"]" in alert
    assert "github.event.workflow_run.event == 'push'" in alert
    assert "github.event.workflow_run.head_branch == 'main'" in alert
    assert "github.event.workflow_run.conclusion == 'failure'" in alert
    assert "permissions:\n  issues: write" in alert
    assert "contents: write" not in alert
    assert "pull-requests: write" not in alert
