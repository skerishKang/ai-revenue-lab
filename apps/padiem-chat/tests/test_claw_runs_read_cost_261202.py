"""Reading the run history costs what the screen shows, not what the account holds.

Two reads walked an owner's whole run history:

* before the history is listed, an unanswered confirmation card past its window
  is retired. The statement could only be narrowed to the owner by index, so it
  visited every run row of that owner to test the status;
* opening a saved conversation asked for the plain list and picked the
  conversation's unfinished run out of it. For a grade without a list cap that
  list is every run the owner ever made.

These tests build one heavy account (4,000 conversations, 9,000 runs, roughly
half of them never settled) on the real store over every committed migration and
check three things: the work a read does stays far below one step per run row,
the answer stays one page, and the values the screen uses are the ones it used
before.

Nothing here waits or polls. Every loop runs over a fixed list built by the
fixture, so each test ends when that list ends.
"""
from __future__ import annotations

import asyncio
import json
import re
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from padiem_ai_core import pc_tool_limits
from starlette.requests import Request

from app import claw_routes
from app.history import MAX_CLAW_RUNS
from app.pc_command_confirmation import STATUS_AWAITING_CONFIRMATION, STATUS_EXPIRED
from _support.confirmation_card import UID, WORKSPACE, _fixture

OTHER_OWNER = "usr_" + "9" * 32
OWNER_RUNS = 9000
CONVERSATIONS = 4000
#: One conversation holds a long tail of runs, half of them unfinished.
BUSY = "chat_" + "b" * 32
BUSY_RUNS = 2000
#: Another is long too, and everything in it ended.
SETTLED = "chat_" + "5" * 32
SETTLED_RUNS = 400
#: Its newest unfinished run has an id the conversation screen does not continue.
MASKED = "chat_" + "a" * 32
#: Only runs the conversation screen does not continue are unfinished here.
UNCONTINUED = "chat_" + "e" * 32
STARTED = datetime.now(timezone.utc)
#: The run id shape the conversation screen continues (its own check).
SCREEN_RUN_ID = re.compile(r"^chat_pcq_[0-9a-f]{32}$")
UNFINISHED = ("pending", "running")


def _stamp(offset: int) -> str:
    moment = STARTED + timedelta(seconds=offset)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _conversation(index: int) -> str:
    return "chat_%032x" % index


def _run(index: int, *, conversation: str, status: str, action: str = "pc_files_query",
         owner: str = UID, screen_id: bool = True, title: str | None = None,
         summary: str | None = "found 3 files") -> tuple:
    run_id = ("chat_pcq_%032x" if screen_id else "run_%032x") % index
    stamp = _stamp(index)
    return (
        "crh_%032x" % index, owner, run_id, "web", action,
        title if title is not None else "PC file question %06d in the downloads folder" % index,
        status, stamp, stamp, summary, None, None, None, conversation, WORKSPACE,
    )


def _heavy_account(connection) -> None:
    """One owner with 4,000 conversations and 9,000 runs, plus another owner."""

    conversations = [BUSY, SETTLED, MASKED, UNCONTINUED] + [
        _conversation(index) for index in range(CONVERSATIONS - 4)]
    connection.executemany(
        "INSERT INTO conversations (id, user_id, title, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
        [(cid, UID, "conversation", _stamp(0), _stamp(0)) for cid in conversations],
    )
    rows = []
    others = conversations[4:]
    for index in range(OWNER_RUNS - 6):
        turn = index % 100
        status = "running" if turn < 51 else "completed" if turn < 80 else "failed" if turn < 98 else "pending"
        if index < BUSY_RUNS:
            rows.append(_run(index, conversation=BUSY, status=status))
        elif index < BUSY_RUNS + SETTLED_RUNS:
            rows.append(_run(index, conversation=SETTLED, status="completed"))
        elif index % 40 == 0:
            # A finished Claw thread turn: the sidebar reads these to label a thread.
            rows.append(_run(index, conversation=others[index % len(others)], status="completed",
                             action="general", screen_id=False, title="Claw: weekly summary",
                             summary="x" * 400))
        else:
            rows.append(_run(index, conversation=others[index % len(others)], status=status))
    last = OWNER_RUNS - 6
    rows += [
        _run(last, conversation=MASKED, status="completed"),
        _run(last + 1, conversation=MASKED, status="running"),
        _run(last + 2, conversation=MASKED, status="running", action="txt_read", screen_id=False),
        _run(last + 3, conversation=UNCONTINUED, status="pending", action="txt_read", screen_id=False),
        _run(last + 4, conversation=UNCONTINUED, status="completed"),
        _run(last + 5, conversation=others[0], status="completed"),
    ]
    # Another owner's unfinished run names the same conversation id text.
    rows += [_run(OWNER_RUNS + index, conversation=BUSY if index % 2 else _conversation(index),
                  status="running", owner=OTHER_OWNER) for index in range(300)]
    connection.executemany(
        "INSERT INTO claw_run_history (id, user_id, run_id, channel, action, title, status, created_at, "
        "updated_at, result_summary, artifact_document_id, artifact_filename, artifact_media_type, "
        "conversation_id, workspace_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )


@pytest.fixture
def heavy(tmp_path, monkeypatch):
    store, connection = _fixture(tmp_path, memory=True)
    _heavy_account(connection)
    monkeypatch.setattr(claw_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(claw_routes, "current_user_id", lambda request: UID)
    return store, connection


def _no_list_cap(store) -> None:
    """Read as the grade whose run list has no cap."""

    async def verified(user_id):
        return pc_tool_limits.ADMIN_LIMITS

    store._verified_pc_limits_for_owner = verified


async def _get(store, query: str = ""):
    """The real route handler, called the way the app calls it."""

    app = SimpleNamespace(state=SimpleNamespace(history_store=store))
    request = Request({
        "type": "http", "method": "GET", "path": "/api/claw/runs",
        "query_string": query.encode("ascii"), "headers": [], "app": app,
    })
    response = await claw_routes.claw_runs_history(request)
    return response.status_code, json.loads(response.body), len(response.body)


@contextmanager
def _watch(connection):
    """Count the database engine's steps and keep the statements it ran."""

    seen = SimpleNamespace(steps=0, statements=[])

    def tick():
        seen.steps += 1
        return 0

    connection.set_progress_handler(tick, 1)
    connection.set_trace_callback(seen.statements.append)
    try:
        yield seen
    finally:
        connection.set_trace_callback(None)
        connection.set_progress_handler(None, 1)


def _plan(connection, statement: str) -> str:
    return " / ".join(row[3] for row in connection.execute("EXPLAIN QUERY PLAN " + statement))


def _row_bytes(run: dict) -> int:
    return len(json.dumps(run, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _screen_pick(runs: list[dict], conversation_id: str):
    """The conversation screen's own rule for the run it keeps showing."""

    for run in runs:
        if (SCREEN_RUN_ID.match(run["run_id"]) and run["status"] in UNFINISHED
                and (run.get("session") or {}).get("conversation_id") == conversation_id):
            return run
    return None


def _owner_rows(connection) -> int:
    return connection.execute(
        "SELECT count(*) FROM claw_run_history WHERE user_id=?", (UID,)).fetchone()[0]


def test_the_account_is_as_heavy_as_it_is_meant_to_be(heavy):
    _, connection = heavy
    assert _owner_rows(connection) == OWNER_RUNS
    assert connection.execute(
        "SELECT count(*) FROM conversations WHERE user_id=?", (UID,)).fetchone()[0] == CONVERSATIONS
    unfinished = connection.execute(
        "SELECT count(*) FROM claw_run_history WHERE user_id=? AND status IN (?, ?)",
        (UID, *UNFINISHED)).fetchone()[0]
    assert unfinished > OWNER_RUNS // 3


def test_retiring_old_cards_does_not_walk_the_owners_history(heavy):
    store, connection = heavy

    async def scenario():
        # Nothing is waiting: the statement has nothing to change and little to read.
        with _watch(connection) as idle:
            assert await store.expire_stale_confirmation_cards(UID) == 0
        assert idle.steps < OWNER_RUNS // 10, idle.steps
        update = next(text for text in idle.statements if text.startswith("UPDATE claw_run_history"))
        assert "idx_claw_run_history_user_status_created" in _plan(connection, update)

        # One card past its window and one still inside it, among 9,000 other rows.
        now = datetime.now(timezone.utc)
        fresh = now.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        _old_stamp = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        connection.executemany(
            "INSERT INTO claw_run_history (id, user_id, run_id, channel, action, title, status, created_at, "
            "updated_at, conversation_id, workspace_id) VALUES (?, ?, ?, 'web', 'pc_command', 'card', ?, ?, ?, ?, ?)",
            [("crh_old_card", UID, "run_old_card", STATUS_AWAITING_CONFIRMATION, _old_stamp, _old_stamp,
              BUSY, WORKSPACE),
             ("crh_new_card", UID, "run_new_card", STATUS_AWAITING_CONFIRMATION, fresh, fresh,
              BUSY, WORKSPACE)],
        )
        before = dict(connection.execute(
            "SELECT status, count(*) FROM claw_run_history WHERE user_id=? GROUP BY status", (UID,)))
        with _watch(connection) as busy:
            assert await store.expire_stale_confirmation_cards(UID) == 1
        assert busy.steps < OWNER_RUNS // 10, busy.steps
        after = dict(connection.execute(
            "SELECT status, count(*) FROM claw_run_history WHERE user_id=? GROUP BY status", (UID,)))
        status = dict(connection.execute(
            "SELECT run_id, status FROM claw_run_history WHERE run_id IN ('run_old_card', 'run_new_card')"))
        assert status == {"run_old_card": STATUS_EXPIRED, "run_new_card": STATUS_AWAITING_CONFIRMATION}
        # Exactly one row moved, and only between those two states.
        assert after[STATUS_AWAITING_CONFIRMATION] == before[STATUS_AWAITING_CONFIRMATION] - 1
        assert after[STATUS_EXPIRED] == before.get(STATUS_EXPIRED, 0) + 1
        assert {key: value for key, value in after.items()
                if key not in (STATUS_AWAITING_CONFIRMATION, STATUS_EXPIRED)} == {
            key: value for key, value in before.items()
            if key not in (STATUS_AWAITING_CONFIRMATION, STATUS_EXPIRED)}

    asyncio.run(scenario())


@pytest.mark.parametrize("page", [10, 30])
def test_a_page_of_the_history_is_a_page_however_long_the_history_is(heavy, page):
    store, connection = heavy
    _no_list_cap(store)

    async def scenario():
        with _watch(connection) as seen:
            status, body, size = await _get(store, "limit=%d" % page)
        assert status == 200 and body["ok"] is True and body["has_more"] is True
        runs = body["runs"]
        assert len(runs) == page
        assert seen.steps < OWNER_RUNS, seen.steps
        newest = connection.execute(
            "SELECT run_id, channel, action, title, status, conversation_id FROM claw_run_history "
            "WHERE user_id=? ORDER BY created_at DESC LIMIT ?", (UID, page)).fetchall()
        # What the sidebar reads off each run to label a Claw thread, unchanged.
        assert [(run["run_id"], run["channel"], run["action"], run["title"], run["status"],
                 run["session"]["conversation_id"]) for run in runs] == [tuple(row) for row in newest]
        assert size <= (page + 1) * max(_row_bytes(run) for run in runs)

    asyncio.run(scenario())


def test_opening_a_conversation_reads_its_unfinished_runs_and_nothing_else(heavy):
    store, connection = heavy
    _no_list_cap(store)

    async def scenario():
        # What the screen used to receive for this grade: every run of the owner.
        status, everything, whole_size = await _get(store)
        assert status == 200 and len(everything["runs"]) == OWNER_RUNS
        widest = max(_row_bytes(run) for run in everything["runs"])

        sample = [BUSY, SETTLED, MASKED, UNCONTINUED] + [_conversation(index) for index in range(60)]
        sample.append("chat_" + "0f" * 16)  # a conversation the owner never had
        picked = 0
        for conversation_id in sample:
            with _watch(connection) as seen:
                status, body, size = await _get(store, "conversation_id=%s&unfinished=1" % conversation_id)
            assert status == 200 and body["ok"] is True
            runs = body["runs"]
            # One page at most, and nothing but this conversation's unfinished runs.
            assert len(runs) <= MAX_CLAW_RUNS
            assert size <= (MAX_CLAW_RUNS + 1) * widest
            assert all(run["status"] in UNFINISHED for run in runs)
            assert all(run["session"] == {"conversation_id": conversation_id} for run in runs)
            assert [run["created_at"] for run in runs] == sorted(
                (run["created_at"] for run in runs), reverse=True)
            # The work follows the conversation, not the account.
            assert seen.steps < OWNER_RUNS, (conversation_id, seen.steps)
            select = next(text for text in seen.statements if text.startswith("SELECT run_id, channel"))
            assert "idx_claw_run_history_user_conversation_created" in _plan(connection, select)
            # The run the screen keeps showing is the one it picked from the whole list.
            before = _screen_pick(everything["runs"], conversation_id)
            after = _screen_pick(runs, conversation_id)
            assert after == before, conversation_id
            picked += after is not None

        assert picked > 20
        status, body, size = await _get(store, "conversation_id=%s&unfinished=1" % BUSY)
        assert len(body["runs"]) == MAX_CLAW_RUNS and body["has_more"] is True
        assert size * 100 < whole_size
        assert (await _get(store, "conversation_id=%s&unfinished=1" % SETTLED))[1] == {
            "ok": True, "runs": [], "has_more": False}
        # The newest unfinished run there is one the screen does not continue; the
        # screen still reaches the older one behind it.
        masked = (await _get(store, "conversation_id=%s&unfinished=1" % MASKED))[1]["runs"]
        assert [SCREEN_RUN_ID.match(run["run_id"]) is not None for run in masked] == [False, True]
        assert _screen_pick(masked, MASKED) == masked[1]
        assert _screen_pick((await _get(store, "conversation_id=%s&unfinished=1" % UNCONTINUED))[1]["runs"],
                            UNCONTINUED) is None

    asyncio.run(scenario())


def test_each_narrowing_works_alone_and_an_explicit_limit_still_counts(heavy):
    store, connection = heavy
    _no_list_cap(store)

    async def scenario():
        status, body, _ = await _get(store, "conversation_id=%s" % SETTLED)
        assert status == 200 and len(body["runs"]) == MAX_CLAW_RUNS and body["has_more"] is True
        assert {run["status"] for run in body["runs"]} == {"completed"}
        assert all(run["session"] == {"conversation_id": SETTLED} for run in body["runs"])

        status, body, _ = await _get(store, "unfinished=1")
        assert status == 200 and len(body["runs"]) == MAX_CLAW_RUNS and body["has_more"] is True
        assert all(run["status"] in UNFINISHED for run in body["runs"])

        status, body, _ = await _get(store, "conversation_id=%s&unfinished=1&limit=5" % BUSY)
        assert status == 200 and len(body["runs"]) == 5 and body["has_more"] is True
        wanted = connection.execute(
            "SELECT run_id FROM claw_run_history WHERE user_id=? AND conversation_id=? "
            "AND status IN (?, ?) ORDER BY created_at DESC LIMIT 5", (UID, BUSY, *UNFINISHED)).fetchall()
        assert [run["run_id"] for run in body["runs"]] == [row[0] for row in wanted]

    asyncio.run(scenario())


def test_another_owners_runs_never_come_back(heavy, monkeypatch):
    store, connection = heavy
    foreign = _conversation(4)  # the other owner has an unfinished run under this id text

    async def scenario():
        assert connection.execute(
            "SELECT count(*) FROM claw_run_history WHERE user_id=? AND conversation_id=?",
            (OTHER_OWNER, BUSY)).fetchone()[0] > 0
        runs = (await _get(store, "conversation_id=%s&unfinished=1" % BUSY))[1]["runs"]
        mine = {row[0] for row in connection.execute(
            "SELECT run_id FROM claw_run_history WHERE user_id=?", (UID,))}
        assert runs and all(run["run_id"] in mine for run in runs)

        monkeypatch.setattr(claw_routes, "current_user_id", lambda request: OTHER_OWNER)
        theirs = (await _get(store, "conversation_id=%s&unfinished=1" % foreign))[1]["runs"]
        assert [run["run_id"] for run in theirs] == ["chat_pcq_%032x" % (OWNER_RUNS + 4)]
        # The first owner's long conversation holds nothing for this one.
        seen = (await _get(store, "conversation_id=%s" % SETTLED))[1]
        assert seen == {"ok": True, "runs": [], "has_more": False}

    asyncio.run(scenario())


@pytest.mark.parametrize("query, code", [
    ("conversation_id=", "invalid_conversation_id"),
    ("conversation_id=not-a-conversation", "invalid_conversation_id"),
    ("conversation_id=chat_%s' OR 1=1" % ("c" * 32), "invalid_conversation_id"),
    ("unfinished=0", "invalid_unfinished"),
    ("unfinished=true", "invalid_unfinished"),
    ("unfinished=", "invalid_unfinished"),
])
def test_a_malformed_narrowing_is_refused_before_anything_is_read(heavy, query, code):
    store, connection = heavy

    async def scenario():
        with _watch(connection) as seen:
            status, body, _ = await _get(store, query.replace(" ", "%20").replace("'", "%27"))
        assert status == 400 and body["error"]["code"] == code
        assert seen.statements == []

    asyncio.run(scenario())


def test_a_call_that_names_nothing_is_the_list_it_always_was(heavy):
    store, connection = heavy

    async def scenario():
        # The capped grade: its own cap, newest first, and no more-marker without a limit.
        with _watch(connection) as seen:
            status, body, _ = await _get(store)
        assert status == 200 and body["has_more"] is False
        newest = [row[0] for row in connection.execute(
            "SELECT run_id FROM claw_run_history WHERE user_id=? ORDER BY created_at DESC LIMIT ?",
            (UID, MAX_CLAW_RUNS))]
        assert [run["run_id"] for run in body["runs"]] == newest
        select = next(text for text in seen.statements if text.startswith("SELECT run_id, channel"))
        assert select.endswith(
            "FROM claw_run_history WHERE user_id='%s' ORDER BY created_at DESC LIMIT %d" % (UID, MAX_CLAW_RUNS))

        with _watch(connection) as seen:
            scoped = await store.list_recent_claw_runs(UID, 5, WORKSPACE)
        assert [run["run_id"] for run in scoped] == newest[:5]
        select = next(text for text in seen.statements if text.startswith("SELECT run_id, channel"))
        assert select.endswith(
            "FROM claw_run_history WHERE user_id='%s' AND workspace_id='%s' ORDER BY created_at DESC LIMIT 5"
            % (UID, WORKSPACE))

        # The grade without a cap still receives everything when it names nothing.
        _no_list_cap(store)
        status, body, _ = await _get(store)
        assert status == 200 and body["has_more"] is False and len(body["runs"]) == OWNER_RUNS

    asyncio.run(scenario())


def test_a_store_that_only_knows_the_old_call_still_answers_it(monkeypatch):
    class OldStore:
        def __init__(self):
            self.calls = []

        async def list_recent_claw_runs(self, user_id, limit=None):
            self.calls.append((user_id, limit))
            return []

    monkeypatch.setattr(claw_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(claw_routes, "current_user_id", lambda request: UID)

    async def scenario():
        store = OldStore()
        assert (await _get(store))[0] == 200
        assert (await _get(store, "limit=10"))[0] == 200
        assert store.calls == [(UID, None), (UID, 11)]
        # It cannot narrow, so a narrowed read fails closed instead of answering wide.
        status, body, _ = await _get(store, "unfinished=1")
        assert status == 503 and body["error"]["code"] == "run_history_read_failed"
        assert len(store.calls) == 2

    asyncio.run(scenario())


def test_the_two_indexes_are_the_ones_the_reads_need(heavy):
    _, connection = heavy
    columns = {
        name: [row[2] for row in connection.execute("PRAGMA index_info(%s)" % name)]
        for name in ("idx_claw_run_history_user_status_created",
                     "idx_claw_run_history_user_conversation_created")
    }
    assert columns == {
        "idx_claw_run_history_user_status_created": ["user_id", "status", "created_at"],
        "idx_claw_run_history_user_conversation_created":
            ["user_id", "conversation_id", "created_at", "status"],
    }
