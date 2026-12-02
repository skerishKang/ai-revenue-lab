"""The sidebar's Claw label is asked for the conversations on screen.

A saved conversation that holds a completed Claw turn is labelled as a Claw
thread, and the label decides which screen it opens on. The sidebar used to
look for that turn among the owner's newest thirty runs. An account that runs a
lot of PC work through a connector has nothing but PC runs there, so every
label was lost.

These tests build such an account on the real store over every committed
migration and call the real route handler: the old read finds no thread at all,
and the new read answers for exactly the conversations it is asked about,
however much other work the account has done.

Nothing waits or polls: every loop runs over a fixed list built by the fixture.
"""
from __future__ import annotations

import asyncio
import json
import re
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from app import claw_routes
from app.history_constants import CONNECTOR_RUN_TITLE_PREFIX
from app.history_conversation_page import CONVERSATION_PAGE_MAX
from _support.confirmation_card import UID, WORKSPACE, _fixture

OTHER_OWNER = "usr_" + "9" * 32
STARTED = datetime(2026, 10, 10, tzinfo=timezone.utc)
CLAW_THREADS = 60
PC_RUNS = 3000
SCREEN_CONVERSATION = re.compile(r"^chat_[a-f0-9]{32}$")


def _stamp(offset: int) -> str:
    moment = STARTED + timedelta(seconds=offset)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _thread(index: int) -> str:
    return "chat_" + "c1a0" + "%028x" % index


def _plain(index: int) -> str:
    return "chat_" + "0b1a" + "%028x" % index


def _tool(index: int) -> str:
    return "chat_" + "7001" + "%028x" % index


FAILED_ONLY = _plain(900)
OTHER_CHANNEL = _plain(901)
TITLED = _plain(902)
TWO_TURNS = _thread(0)
FOREIGN = _plain(903)


def _row(index: int, *, conversation: str, action: str, title: str, status: str = "completed",
         channel: str = "web", owner: str = UID) -> tuple:
    stamp = _stamp(index)
    return ("crh_%032x" % index, owner, "run_%032x" % index, channel, action, title, status,
            stamp, stamp, "ok", conversation, WORKSPACE)


def _busy_account(connection) -> None:
    """Sixty Claw threads, then three thousand newer PC runs through a connector."""

    conversations = ([_thread(i) for i in range(CLAW_THREADS)] + [_plain(i) for i in range(40)]
                     + [FAILED_ONLY, OTHER_CHANNEL, TITLED] + [_tool(i) for i in range(30)])
    connection.executemany(
        "INSERT INTO conversations (id, user_id, title, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
        [(cid, UID, "conversation", _stamp(0), _stamp(0)) for cid in conversations],
    )
    rows = []
    serial = 0
    for index in range(CLAW_THREADS):
        rows.append(_row(serial, conversation=_thread(index), action="general", title="Claw: 주간 요약"))
        serial += 1
    # A second, newer Claw turn in one thread: the newest one is the answer.
    rows.append(_row(serial, conversation=TWO_TURNS, action="general", title="Claw: 다시"))
    serial += 1
    rows.append(_row(serial, conversation=FAILED_ONLY, action="general", title="Claw: 실패", status="failed"))
    rows.append(_row(serial + 1, conversation=OTHER_CHANNEL, action="general", title="알림", channel="schedule"))
    rows.append(_row(serial + 2, conversation=TITLED, action="xlsx_p01", title="Claw: 견적서"))
    rows.append(_row(serial + 3, conversation=FOREIGN, action="general", title="Claw: 남의 것", owner=OTHER_OWNER))
    serial += 4
    for index in range(PC_RUNS):
        # PC work lands in connector conversations, in plain ones, and inside Claw threads too.
        target = (_tool(index % 30), _plain(index % 40), _thread(index % CLAW_THREADS))[index % 3]
        rows.append(_row(serial, conversation=target, action="pc_files_query",
                         title=CONNECTOR_RUN_TITLE_PREFIX + "외부 AI 도구 요청: pc_read",
                         status=("completed", "failed")[index % 7 == 0]))
        serial += 1
    connection.executemany(
        "INSERT INTO claw_run_history (id, user_id, run_id, channel, action, title, status, created_at, "
        "updated_at, result_summary, conversation_id, workspace_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )


@pytest.fixture
def busy(tmp_path, monkeypatch):
    store, connection = _fixture(tmp_path, memory=True)
    _busy_account(connection)
    monkeypatch.setattr(claw_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(claw_routes, "current_user_id", lambda request: UID)
    return store, connection


async def _get(store, query: str = ""):
    app = SimpleNamespace(state=SimpleNamespace(history_store=store))
    request = Request({
        "type": "http", "method": "GET", "path": "/api/claw/runs",
        "query_string": query.encode("ascii"), "headers": [], "app": app,
    })
    response = await claw_routes.claw_runs_history(request)
    return response.status_code, json.loads(response.body), len(response.body)


@contextmanager
def _watch(connection):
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


def _labelled(runs: list[dict]) -> set[str]:
    """The sidebar's own rule for a Claw thread, applied to the rows it receives."""

    found = set()
    for run in runs:
        conversation_id = (run.get("session") or {}).get("conversation_id") or ""
        if (run["channel"] == "web"
                and (run["action"] == "general" or run["title"].startswith("Claw:"))
                and run["status"] == "completed" and SCREEN_CONVERSATION.match(conversation_id)):
            found.add(conversation_id)
    return found


def test_the_newest_thirty_runs_of_this_account_hold_no_claw_turn(busy):
    store, _ = busy

    async def scenario():
        status, body, _ = await _get(store, "limit=30")
        assert status == 200 and len(body["runs"]) == 30
        assert {run["action"] for run in body["runs"]} == {"pc_files_query"}
        # What the sidebar used to read: not one thread to label.
        assert _labelled(body["runs"]) == set()

    asyncio.run(scenario())


def test_asking_about_the_conversations_on_screen_labels_every_claw_thread(busy):
    store, connection = busy
    on_screen = [_thread(i) for i in range(12)] + [_plain(i) for i in range(6)] + [FAILED_ONLY, OTHER_CHANNEL]

    async def scenario():
        with _watch(connection) as seen:
            status, body, size = await _get(store, "claw_threads=" + ",".join(on_screen))
        assert status == 200 and body["ok"] is True and body["has_more"] is False
        runs = body["runs"]
        assert _labelled(runs) == {_thread(i) for i in range(12)}
        # One row for each thread and none for anything else.
        assert sorted(run["session"]["conversation_id"] for run in runs) == sorted(_thread(i) for i in range(12))
        assert [run["created_at"] for run in runs] == sorted((run["created_at"] for run in runs), reverse=True)
        # The newest Claw turn of a thread is the one that answers for it.
        assert next(run for run in runs if run["session"]["conversation_id"] == TWO_TURNS)["title"] == "Claw: 다시"
        widest = max(len(json.dumps(run, ensure_ascii=False)) for run in runs)
        assert size <= (len(on_screen) + 1) * widest
        select = next(text for text in seen.statements if text.startswith("SELECT * FROM (SELECT run_id"))
        plan = " / ".join(row[3] for row in connection.execute("EXPLAIN QUERY PLAN " + select))
        assert "idx_claw_run_history_user_conversation_created" in plan
        assert "SCAN claw_run_history" not in plan

    asyncio.run(scenario())


def test_the_work_follows_the_conversations_asked_about_not_the_account(busy):
    store, connection = busy
    question = "claw_threads=" + ",".join([_thread(i) for i in range(12)] + [_plain(i) for i in range(8)])

    async def scenario():
        with _watch(connection) as before:
            first = (await _get(store, question))[1]
        # The account doubles its PC work, all of it in conversations nobody asked about.
        connection.executemany(
            "INSERT INTO claw_run_history (id, user_id, run_id, channel, action, title, status, created_at, "
            "updated_at, result_summary, conversation_id, workspace_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [_row(100000 + index, conversation=_tool(index % 30), action="pc_files_query",
                  title=CONNECTOR_RUN_TITLE_PREFIX + "외부 AI 도구 요청: pc_shell")
             for index in range(PC_RUNS)],
        )
        with _watch(connection) as after:
            second = (await _get(store, question))[1]
        assert second == first
        assert after.steps <= before.steps, (before.steps, after.steps)
        # And it is far less than one step for every run row the account holds.
        total = connection.execute(
            "SELECT count(*) FROM claw_run_history WHERE user_id=?", (UID,)).fetchone()[0]
        assert total > 2 * PC_RUNS and after.steps < total

    asyncio.run(scenario())


def test_a_turn_titled_as_claws_marks_its_thread_and_other_turns_do_not(busy):
    store, _ = busy

    async def scenario():
        asked = [TITLED, FAILED_ONLY, OTHER_CHANNEL, _plain(1), _tool(1), "chat_" + "f" * 32]
        runs = (await _get(store, "claw_threads=" + ",".join(asked)))[1]["runs"]
        assert [run["session"]["conversation_id"] for run in runs] == [TITLED]
        assert _labelled(runs) == {TITLED}

    asyncio.run(scenario())


def test_a_full_page_of_fifty_is_one_read_and_a_repeated_id_counts_once(busy):
    store, connection = busy

    async def scenario():
        asked = [_thread(i) for i in range(CONVERSATION_PAGE_MAX)]
        with _watch(connection) as seen:
            status, body, _ = await _get(store, "claw_threads=" + ",".join(asked + asked[:5]))
        assert status == 200 and len(body["runs"]) == CONVERSATION_PAGE_MAX
        assert len([text for text in seen.statements if text.startswith("SELECT * FROM (SELECT run_id")]) == 1

    asyncio.run(scenario())


def test_another_owners_thread_is_never_answered_for(busy, monkeypatch):
    store, _ = busy

    async def scenario():
        mine = (await _get(store, "claw_threads=" + ",".join([FOREIGN, _thread(3)])))[1]["runs"]
        assert [run["session"]["conversation_id"] for run in mine] == [_thread(3)]

        monkeypatch.setattr(claw_routes, "current_user_id", lambda request: OTHER_OWNER)
        theirs = (await _get(store, "claw_threads=" + ",".join([FOREIGN, _thread(3)])))[1]["runs"]
        assert [run["session"]["conversation_id"] for run in theirs] == [FOREIGN]

    asyncio.run(scenario())


@pytest.mark.parametrize("query", [
    "claw_threads=",
    "claw_threads=not-a-conversation",
    "claw_threads=" + _thread(1) + ",",
    "claw_threads=" + _thread(1) + ",bad",
    "claw_threads=" + ",".join(_thread(i) for i in range(CONVERSATION_PAGE_MAX + 1)),
    "claw_threads=" + _thread(1) + "&limit=30",
    "claw_threads=" + _thread(1) + "&conversation_id=" + _thread(1),
    "claw_threads=" + _thread(1) + "&unfinished=1",
])
def test_a_malformed_question_is_refused_before_anything_is_read(busy, query):
    store, connection = busy

    async def scenario():
        with _watch(connection) as seen:
            status, body, _ = await _get(store, query)
        assert status == 400 and body["error"]["code"] == "invalid_claw_threads"
        assert seen.statements == []

    asyncio.run(scenario())


def test_a_store_that_cannot_answer_says_so_instead_of_answering_wide(monkeypatch):
    class OldStore:
        async def list_recent_claw_runs(self, user_id, limit=None):
            raise AssertionError("the list is not the answer to this question")

    monkeypatch.setattr(claw_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(claw_routes, "current_user_id", lambda request: UID)

    async def scenario():
        status, body, _ = await _get(OldStore(), "claw_threads=" + _thread(1))
        assert status == 503 and body["error"]["code"] == "run_history_unavailable"

    asyncio.run(scenario())
