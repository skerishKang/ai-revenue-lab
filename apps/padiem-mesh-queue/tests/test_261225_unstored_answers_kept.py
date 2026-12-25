"""#9124 - how long the queue keeps the answer of a session operation or a screen step that nobody stored.

What was done on the PC (a session opened, typed into or stopped; a click, a text, keys) stays until it is
stored, but no longer than the PC outputs beside it are kept: its answer is the only trace. What only asked (a session's read or status, a look at the screen)
leaves after a day. Both leave with their conversation, their job or their account. The rigs are the ones of
test_261225_chat_session_result and test_261225_chat_desktop_result. One test goes through all the operations
of a rig on one PC, because putting the server together is what takes the time.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import secrets
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "claw-connect"))
sys.path.insert(0, str(Path(__file__).resolve().parent / "_support"))
from app.mcp_gateway_session import build_session_material  # noqa: E402
from padiem_ai_core.output_store import DEFAULT_RETENTION_SECONDS, RETENTION_SECONDS_ENV  # noqa: E402
import pc_helper_sessions as sessions  # noqa: E402
from test_9124_helper_commands import OWNER, _run, make_loop  # noqa: E402,F401
from test_261224_chat_direct_result import _executor, _receipts, _switch  # noqa: E402
from test_261225_chat_desktop_result import SCREEN, Screens, _frame  # noqa: E402
from test_261225_chat_session_result import SAYS, Sessions  # noqa: E402
from queue_result_cuts import look  # noqa: E402

DID = {"sessions": ["start", "input", "stop"], "screens": ["click", "type", "keys"]}
ASKED = {"sessions": ["read", "status"], "screens": ["capture"]}
ENDS = {"sessions": ("done", "exited"), "screens": ("done", "acted")}
PAST = "2020-01-01T00:00:00Z"


class Left:
    """One PC whose finished operations nobody stored, and the PC is off."""

    def __init__(self, rig, make_loop, tmp_path, monkeypatch):  # noqa: F811
        self.rig, self.made = rig, (make_loop, tmp_path, monkeypatch)

    async def begin(self):
        if self.rig == "screens":
            self.pc = await Screens(*self.made).begin(on=False)
        else:
            self.pc = await Sessions().begin(self.made[0], on=False)
        self.loop = self.pc.loop
        self.reports = self.loop.queue.state.pc_helper_report_store
        return self

    async def leave(self, op, *, closed=False, own_run=True):
        """One operation done and answered, its answer left in the queue; the job's number.

        closed: so long ago that the job's time and its lease are over and the queue has closed the job
        without an answer. own_run: in a conversation run of its own (a click belongs to its look's run).
        """
        pc, loop = self.pc, self.loop
        run = "run_" + secrets.token_hex(16)
        if self.rig == "screens":
            assert await pc.take() is None                       # the helper is there: it has just asked
            job = await pc.taken(op, **({"run_id": run} if own_run and op != "click" else {}))
            await pc.report(job, _frame(op))
        else:
            assert await loop.take(pc.key, headers=SAYS) is None
            job = await pc.taken(op, run=run)
            await loop.run_job(pc.key, job, stdout=pc.answer(op, job))
        assert self.kept(job) and _receipts(loop, job) == [], op
        if closed:
            loop.queue_db.execute("UPDATE oracle_mesh_dispatch SET expires_at=?, claimed_until=? WHERE dispatch_id=?",
                                  (PAST, PAST, job))
            loop.queue_db.execute("UPDATE queue_helper_jobs SET lease_until=? WHERE dispatch_id=?", (PAST, job))
            assert await loop.authority.oldest_pending_oracle_mesh_dispatch() is None
            assert loop.dispatch(job)[:2] == ("failed", "no_reply"), op
        return job

    def kept(self, job):
        """Its row and its bytes: both here or both gone."""
        row = self.loop.queue_db.execute(
            "SELECT 1 FROM queue_helper_report_inbox WHERE dispatch_id=?", (job,)).fetchone() is not None
        directory = self.reports.directory
        files = directory.is_dir() and any(path.name.startswith(job) for path in directory.iterdir())
        assert files is row, job
        return row

    async def after(self, **time):
        """That much later nobody has asked for anything, and the queue tidies up."""
        later = max(self.loop.now, datetime.now(timezone.utc)) + timedelta(**time)
        self.loop.now, self.reports._now = later, lambda: later
        await self.reports.prune(force=True)


@pytest.fixture(params=["sessions", "screens"])
def left(request, make_loop, tmp_path, monkeypatch):  # noqa: F811
    return Left(request.param, make_loop, tmp_path, monkeypatch)


def test_what_was_done_stays_until_it_is_stored_and_is_then_stored_once(left):
    async def run():
        await left.begin()
        loop, told = left.loop, len(left.loop.messages())
        jobs = [await left.leave(op, closed=True) for op in DID[left.rig]]
        for days in (1, 2, 3):                                   # six days in all
            await left.after(days=days)
            assert all(left.kept(job) for job in jobs), days
            assert await _executor(loop) is None                 # after a day the executor does not bring them any more
        _switch(loop, True)
        assert await look(loop) is None
        for op, job in zip(DID[left.rig], jobs):
            assert loop.dispatch(job)[:2] == ENDS[left.rig], op   # what was closed as unknown is set right
            assert _receipts(loop, job) == [(job, "result", 1)] and not left.kept(job), op
        assert len(loop.messages()) == told + len(jobs)
        assert await look(loop) is None and len(loop.messages()) == told + len(jobs)
        await loop.client.aclose()

    _run(run())


def test_what_nobody_ever_stores_leaves_when_the_pc_outputs_would_and_is_named(left, monkeypatch, caplog):
    async def run():
        await left.begin()
        loop = left.loop
        monkeypatch.delenv(RETENTION_SECONDS_ENV, raising=False)
        jobs = [await left.leave(op, closed=True) for op in DID[left.rig]]
        await left.after(seconds=DEFAULT_RETENTION_SECONDS - 60)
        assert all(left.kept(job) for job in jobs) and "never_stored" not in caplog.text
        await left.after(seconds=120)
        assert not any(left.kept(job) for job in jobs)
        assert caplog.text.count("pc_helper_report=dropped reason=never_stored") == len(jobs)
        assert not any(job in record.getMessage() for job in jobs for record in caplog.records if "never_stored" in record.getMessage())
        # It is the setting of the PC outputs, whatever that says.
        monkeypatch.setenv(RETENTION_SECONDS_ENV, str(2 * DEFAULT_RETENTION_SECONDS))
        job = await left.leave(DID[left.rig][-1], closed=True)
        await left.after(seconds=DEFAULT_RETENTION_SECONDS + 60)
        assert left.kept(job)
        await left.after(seconds=DEFAULT_RETENTION_SECONDS)
        assert not left.kept(job)
        await loop.client.aclose()

    _run(run())


def test_what_only_asked_is_stored_within_its_day_and_leaves_after_it(left):
    async def run():
        await left.begin()
        loop = left.loop
        first = [await left.leave(op) for op in ASKED[left.rig]]
        await left.after(hours=23)
        assert all(left.kept(job) for job in first)
        _switch(loop, True)
        assert await look(loop) is None                          # within its day it is stored like anything else
        for job in first:
            assert _receipts(loop, job) == [(job, "result", 1)] and not left.kept(job)
        if left.rig == "screens":
            assert left.pc.jobs.screens.of(first[0]) == SCREEN   # and the click after such a look can be made
        _switch(loop, False)
        late = [await left.leave(op) for op in ASKED[left.rig]]
        await left.after(hours=23)
        assert all(left.kept(job) for job in late)
        await left.after(hours=2)
        assert not any(left.kept(job) for job in late)
        _switch(loop, True)
        assert await look(loop) is None and all(_receipts(loop, job) == [] for job in late)
        await loop.client.aclose()

    _run(run())


def test_it_leaves_with_its_conversation_its_job_or_its_account(left):
    async def run():
        await left.begin()
        loop, database = left.loop, left.loop.queue_db
        by_run, by_job, by_account = [await left.leave(op, closed=True) for op in DID[left.rig]]
        await left.after(days=3)
        assert left.kept(by_run) and left.kept(by_job) and left.kept(by_account)
        run_id, = database.execute("SELECT run_id FROM oracle_mesh_dispatch WHERE dispatch_id=?", (by_run,)).fetchone()
        assert await loop.client.call("forget_run_records", user_id=OWNER, run_ids=[run_id]) == {
            "cleared": [run_id], "waiting": []}
        assert not left.kept(by_run) and left.kept(by_job) and left.kept(by_account)
        database.execute("DELETE FROM oracle_mesh_dispatch WHERE dispatch_id=?", (by_job,))
        await left.after(days=1)
        assert not left.kept(by_job) and left.kept(by_account)
        assert await loop.client.call("delete_account_pc_data", user_id=OWNER) is not None
        assert not left.kept(by_account)
        await loop.client.aclose()

    _run(run())


def test_the_rows_that_only_ask_are_told_by_how_they_begin(make_loop):  # noqa: F811
    """The mark in the query is the beginning of what Chat really writes, for every operation."""
    session = "a" * 32
    operations = {
        "read": [{"session": session}, {"session": session, "offset": 0, "length": 5, "wait_ms": 10000}], "status": [{}],
        "start": [{"terminal": False}, {"shell": "bash", "command": "read"}], "stop": [{"session": session}],
        "input": [{"session": session, "key": "enter"}]}
    loop = make_loop()
    asks = "SELECT " + sessions.only_asks_sql("d") + " FROM (SELECT ? AS command_text) AS d"
    for op, shapes in operations.items():
        for fields in shapes:
            text = build_session_material({"v": 1, "op": op, **fields}, session_scope=session if op == "status" else None)
            assert bool(loop.queue_db.execute(asks, (text,)).fetchone()[0]) is (op in ("read", "status")), (op, fields)
    for text in (None, "", json.dumps({"shell": "powershell", "command": "read"})):
        assert loop.queue_db.execute(asks, (text,)).fetchone()[0] == 0
    asyncio.run(loop.client.aclose())
