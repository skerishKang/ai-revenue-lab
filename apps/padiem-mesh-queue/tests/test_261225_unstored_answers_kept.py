"""#9124 - how long the queue keeps the answer of a session operation or a screen step that nobody stored.

What was done on the PC (a session opened, typed into or stopped; a click, a text, keys) stays until it is
stored: its answer is the only trace. What only asked (a session's read or status, a look at the screen)
leaves after a day. Both leave with their job or their account. The rigs are the ones of
test_261225_chat_session_result and test_261225_chat_desktop_result.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "claw-connect"))
sys.path.insert(0, str(Path(__file__).resolve().parent / "_support"))
from app.mcp_gateway_session import build_session_material  # noqa: E402
import pc_helper_sessions as sessions  # noqa: E402
from test_9124_helper_commands import OWNER, _run, make_loop  # noqa: E402,F401
from test_261224_chat_direct_result import _executor, _receipts, _switch  # noqa: E402
from test_261225_chat_desktop_result import SCREEN, Screens, _frame  # noqa: E402
from test_261225_chat_session_result import Sessions  # noqa: E402
from queue_result_cuts import look  # noqa: E402

DID = ["start", "input", "stop", "click", "type", "keys"]
ASKED = ["read", "status", "capture"]
SCREEN_STEPS = {"capture", "click", "type", "keys"}
PAST = "2020-01-01T00:00:00Z"


class Left:
    """One PC with one finished operation whose answer nobody stored, and the PC is off."""

    def __init__(self, make_loop, tmp_path, monkeypatch):  # noqa: F811
        self.made = make_loop, tmp_path, monkeypatch

    async def begin(self, op):
        self.op = op
        if op in SCREEN_STEPS:
            pc = await Screens(*self.made).begin(on=False)
            job = await pc.taken(op)
            self.sent = await pc.report(job, _frame(op))
        else:
            pc = await Sessions().begin(self.made[0], on=False)
            job = await pc.taken(op)
            self.sent = await pc.loop.run_job(pc.key, job, stdout=pc.answer(op, job))
        self.pc, self.loop, self.job, self.told = pc, pc.loop, job, len(pc.loop.messages())
        self.reports = self.loop.queue.state.pc_helper_report_store
        assert self.kept() and _receipts(self.loop, job) == []
        return self

    def kept(self):
        """Its row and its bytes: both here or both gone."""
        row = self.loop.queue_db.execute(
            "SELECT 1 FROM queue_helper_report_inbox WHERE dispatch_id=?", (self.job,)).fetchone() is not None
        files = [path.name for path in self.reports.directory.iterdir()] if self.reports.directory.is_dir() else []
        assert any(name.startswith(self.job) for name in files) is row
        return row

    async def after(self, **time):
        """That much later nobody has asked for anything, and the queue tidies up."""
        later = max(self.loop.now, datetime.now(timezone.utc)) + timedelta(**time)
        self.loop.now, self.reports._now = later, lambda: later
        await self.reports.prune(force=True)

    async def close(self):
        await self.loop.client.aclose()


@pytest.fixture
def left(make_loop, tmp_path, monkeypatch):  # noqa: F811
    return Left(make_loop, tmp_path, monkeypatch)


@pytest.mark.parametrize("op", DID)
def test_what_was_done_stays_until_it_is_stored_and_is_then_stored_once(left, op):
    async def run():
        await left.begin(op)
        # As it is by then: the job's time and its lease are over, and the queue has closed the job without an answer.
        left.loop.queue_db.execute("UPDATE oracle_mesh_dispatch SET expires_at=?, claimed_until=? WHERE dispatch_id=?",
                                   (PAST, PAST, left.job))
        left.loop.queue_db.execute("UPDATE queue_helper_jobs SET lease_until=? WHERE dispatch_id=?", (PAST, left.job))
        assert await left.loop.authority.oldest_pending_oracle_mesh_dispatch() is None
        assert left.loop.dispatch(left.job)[:2] == ("failed", "no_reply")
        for days in (1, 2, 30):
            await left.after(days=days)
            assert left.kept(), days
            assert await _executor(left.loop) is None            # after a day the executor does not bring it any more
        _switch(left.loop, True)
        assert await look(left.loop) is None
        assert left.loop.dispatch(left.job)[:2] == ("done", "acted" if op in SCREEN_STEPS else "exited")
        assert _receipts(left.loop, left.job) == [(left.job, "result", 1)]
        assert len(left.loop.messages()) == left.told + 1 and not left.kept()
        await left.close()

    _run(run())


@pytest.mark.parametrize("op", ASKED)
def test_what_only_asked_leaves_after_a_day(left, op):
    async def run():
        await left.begin(op)
        await left.after(hours=23)
        assert left.kept()
        await left.after(hours=2)
        assert not left.kept()
        _switch(left.loop, True)
        assert await look(left.loop) is None and _receipts(left.loop, left.job) == []
        await left.close()

    _run(run())


@pytest.mark.parametrize("op", ASKED)
def test_what_only_asked_is_stored_like_anything_else_within_its_day(left, op):
    async def run():
        await left.begin(op)
        await left.after(hours=23)
        _switch(left.loop, True)
        assert await look(left.loop) is None
        assert _receipts(left.loop, left.job) == [(left.job, "result", 1)] and not left.kept()
        if op == "capture":
            assert left.pc.jobs.screens.of(left.job) == SCREEN
        await left.close()

    _run(run())


@pytest.mark.parametrize("gone", ["account", "conversation", "job"])
@pytest.mark.parametrize("op", DID)
def test_it_leaves_with_its_account_its_conversation_or_its_job(left, op, gone):
    async def run():
        await left.begin(op)
        await left.after(days=3)
        assert left.kept()
        database = left.loop.queue_db
        if gone == "account":
            assert await left.loop.client.call("delete_account_pc_data", user_id=OWNER) is not None
        elif gone == "conversation":
            run_id, = database.execute(
                "SELECT run_id FROM oracle_mesh_dispatch WHERE dispatch_id=?", (left.job,)).fetchone()
            # Its lease ran out long ago; the clock of the service is the real one.
            database.execute("UPDATE oracle_mesh_dispatch SET expires_at=?, claimed_until=? WHERE run_id=?", (PAST, PAST, run_id))
            assert await left.loop.client.call("forget_run_records", user_id=OWNER, run_ids=[run_id]) == {
                "cleared": [run_id], "waiting": []}
        else:
            database.execute("DELETE FROM oracle_mesh_dispatch WHERE dispatch_id=?", (left.job,))
            await left.after(days=1)
        assert not left.kept()
        await left.close()

    _run(run())


def test_the_rows_that_only_ask_are_told_by_how_they_begin(make_loop):
    """The mark in the query is the beginning of what Chat really writes, for every operation."""
    session = "a" * 32
    operations = {
        "read": [{"session": session}, {"session": session, "offset": 0, "length": 5, "wait_ms": 10000}], "status": [{}],
        "start": [{"terminal": False}, {"shell": "bash", "command": "read"}], "stop": [{"session": session}],
        "input": [{"session": session, "key": "enter"}]}
    loop = make_loop()
    for op, shapes in operations.items():
        for fields in shapes:
            text = build_session_material({"v": 1, "op": op, **fields}, session_scope=session if op == "status" else None)
            asks, = loop.queue_db.execute(
                "SELECT " + sessions.only_asks_sql("d") + " FROM (SELECT ? AS command_text) AS d", (text,)).fetchone()
            assert bool(asks) is (op in ("read", "status")), (op, fields)
    for text in (None, "", json.dumps({"shell": "powershell", "command": "read"})):
        assert loop.queue_db.execute(
            "SELECT " + sessions.only_asks_sql("d") + " FROM (SELECT ? AS command_text) AS d", (text,)).fetchone()[0] == 0
    asyncio.run(loop.client.aclose())
