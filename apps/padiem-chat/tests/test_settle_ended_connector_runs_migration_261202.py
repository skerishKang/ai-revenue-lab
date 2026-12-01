"""The one-time repair closes only connector runs that are known to have ended.

Before the fix a connector run whose PC command succeeded stayed ``running``
for good. Migration 148 closes the rows that piled up. It runs against live
data, so what matters most is what it leaves alone: a run whose command has not
reported (it may be running this minute), a run touched within the last ten minutes,
and every run another lane owns.

The migration's own SQL is executed here against rows inserted after every
migration has been applied, which is what a deployed database looks like.
Nothing waits: time is moved by writing ``updated_at``.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.history_constants import CONNECTOR_RUN_TITLE_PREFIX
from _support.migrated_db_template import migrated_connection

MIGRATION = Path(__file__).resolve().parents[1] / "migrations" / "148_settle_ended_connector_runs.sql"
OWNER = "usr_" + "a" * 32
CONNECTOR = CONNECTOR_RUN_TITLE_PREFIX + "외부 AI 도구 요청: "


def _ago(**delta) -> str:
    moment = datetime.now(timezone.utc) - timedelta(**delta)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _rows_now() -> dict:
    """name -> (title, action, status, result_summary, updated_at, status afterwards).

    Built when the test runs, not when the module is imported: the ages are
    measured against the clock the migration reads, however long the session
    has been collecting and running other tests.
    """
    return {
        # Ended: the command's result arrived as a success and nobody closed the run.
        "shell_ended": (CONNECTOR + "pc_shell", "pc_files_query", "running", "exited", _ago(days=2), "completed"),
        "read_ended": (CONNECTOR + "pc_read", "pc_files_query", "running", "no_exit_code", _ago(hours=2), "completed"),
        "just_outside_the_window": (CONNECTOR + "pc_shell", "pc_files_query", "running", "exited", _ago(minutes=11), "completed"),
        # In flight or unknown: the command has not reported, however old the row is.
        "running_now": (CONNECTOR + "pc_shell_start", "pc_files_query", "running", None, _ago(minutes=3), "running"),
        "long_running": (CONNECTOR + "pc_shell_start", "pc_files_query", "running", None, _ago(days=9), "running"),
        "waiting_for_its_pc": (CONNECTOR + "pc_shell", "pc_files_query", "pending", None, _ago(days=9), "pending"),
        # Only a run that was running is closed; a staged one is not this repair's to judge.
        "staged_with_a_summary": (CONNECTOR + "pc_shell", "pc_files_query", "pending", "exited", _ago(days=9), "pending"),
        # Touched a moment ago: a call may still be holding it and closes it itself.
        "just_reported": (CONNECTOR + "pc_read", "pc_files_query", "running", "exited", _ago(seconds=20), "running"),
        "just_inside_the_window": (CONNECTOR + "pc_read", "pc_files_query", "running", "exited", _ago(minutes=9), "running"),
        # Already ended some other way.
        "failed": (CONNECTOR + "pc_shell", "pc_files_query", "failed", "exited", _ago(days=2), "failed"),
        "cancelled": (CONNECTOR + "pc_shell", "pc_files_query", "cancelled", None, _ago(days=2), "cancelled"),
        "completed": (CONNECTOR + "pc_read", "pc_files_query", "completed", "exited", _ago(days=2), "completed"),
        # Another lane's run: its own answer closes it.
        "chat_turn": ("PC: 내려받기 폴더 보여줘", "pc_files_query", "running", "exited", _ago(days=2), "running"),
        "file_picker": ("내 PC 파일: 찾기", "pc_files_query", "running", "exited", _ago(days=2), "running"),
        "prefix_inside_the_title": ("PC: " + CONNECTOR + "pc_read", "pc_files_query", "running", "exited", _ago(days=2), "running"),
        # The connector's other action may hold several steps.
        "browser": (CONNECTOR + "pc_browser_open", "pc_browser_query", "running", "exited", _ago(days=2), "running"),
        "claw_turn": ("Claw: 주간 요약", "general", "running", "ok", _ago(days=2), "running"),
    }


@pytest.fixture
def expected() -> dict:
    return _rows_now()


@pytest.fixture
def deployed(expected):
    ROWS = expected
    connection = migrated_connection(":memory:", loader="local_cpython", isolation_level=None,
                                     row_factory=sqlite3.Row)
    connection.executemany(
        "INSERT INTO claw_run_history (id, user_id, run_id, channel, action, title, status, created_at, "
        "updated_at, result_summary) VALUES (?, ?, ?, 'web', ?, ?, ?, ?, ?, ?)",
        [("crh_" + name, OWNER, name, action, title, status, updated, updated, summary)
         for name, (title, action, status, summary, updated, _after) in ROWS.items()],
    )
    try:
        yield connection
    finally:
        connection.close()


def _rows(connection) -> dict:
    return {row["run_id"]: (row["status"], row["updated_at"], row["result_summary"], row["title"])
            for row in connection.execute(
                "SELECT run_id, status, updated_at, result_summary, title FROM claw_run_history")}


def _apply(connection) -> None:
    connection.executescript(MIGRATION.read_text(encoding="utf-8"))


def test_only_runs_known_to_have_ended_are_closed(deployed, expected):
    ROWS = expected
    before = _rows(deployed)

    _apply(deployed)

    after = _rows(deployed)
    assert {name: row[0] for name, row in after.items()} == {
        name: row[5] for name, row in ROWS.items()}
    closed = {name for name in ROWS if before[name][0] != after[name][0]}
    assert closed == {"shell_ended", "read_ended", "just_outside_the_window"}
    # Nothing but the status moved: the time the result arrived is the time it ended.
    assert {name: row[1:] for name, row in after.items()} == {
        name: row[1:] for name, row in before.items()}


def test_a_run_whose_command_has_not_reported_is_never_touched(deployed, expected):
    ROWS = expected
    _apply(deployed)

    after = _rows(deployed)
    for name in ("running_now", "long_running", "waiting_for_its_pc"):
        assert after[name][0] == ROWS[name][2], name
        assert after[name][2] is None


def test_running_it_again_changes_nothing(deployed):
    _apply(deployed)
    once = _rows(deployed)

    _apply(deployed)

    assert _rows(deployed) == once


def test_the_mark_in_the_migration_is_the_one_the_gateway_writes(deployed):
    # The SQL spells the title mark out; this is where a change to it is noticed.
    deployed.execute(
        "INSERT INTO claw_run_history (id, user_id, run_id, channel, action, title, status, created_at, "
        "updated_at, result_summary) VALUES ('crh_mark', ?, 'mark', 'web', 'pc_files_query', ?, 'running', ?, ?, 'exited')",
        (OWNER, CONNECTOR_RUN_TITLE_PREFIX + "x", _ago(days=1), _ago(days=1)))

    _apply(deployed)

    assert _rows(deployed)["mark"][0] == "completed"
