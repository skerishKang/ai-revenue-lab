"""#5015r live SSE settle semantics for a staged run with no verified answer.

Reproduction of the production shape seen on 2026-10-18: the turn
"내 PC 드라이브 목록 알려줘" is resolved by the real
``_requested_natural_pc_query`` resolver to a ``Get-PSDrive`` query, so the
run is staged as ``pending`` before dispatch. The P01/Engine stream then
ended without a verified answer, and nothing ever moved the run out of
``pending`` — no answer, no terminal state, forever.

The settle contract a staged run is allowed to get:

- proven NOT_DISPATCHED or a verified Engine failure settle as ``failed``;
- a verified cancellation settles as ``cancelled``, never as a failure;
- an approval pause, a browser disconnect and an unverifiable outcome are
  never claimed (no status write at all), so the owner keeps the run;
- a verified completion belongs to ``on_completed`` alone and can never be
  overwritten by a late settle: the history UPDATE is atomically guarded,
  and an existing result_summary is never blanked to NULL.
"""
from __future__ import annotations

import asyncio
import sqlite3

from app.history import D1HistoryStore
from app.claw_general_pc_intent import _requested_natural_pc_query

PC_DRIVE_TEXT = "내 PC 드라이브 목록 알려줘"
RUN_ID = "run_b0e1833620f7430d98c525d1"
RUN_SUMMARY = "로컬 PC 드라이브: C:/ (250GB free)"


def test_real_resolver_sends_this_turn_to_the_pc_drive_engine_lane():
    """Guard: the fixture really is the pc_drive_query path, not ordinary chat."""
    matched, command = _requested_natural_pc_query(PC_DRIVE_TEXT)
    assert matched is True
    assert "Get-PSDrive" in command


OWNER = "usr_owner_1"


# --- the real D1-ish guard: a verified completion can never be overwritten ---


class _FakeStatement:
    def __init__(self, conn: sqlite3.Connection, sql: str):
        self._conn = conn
        self._sql = sql
        self._values: tuple = ()

    def bind(self, *values):
        self._values = values
        return self

    def _execute(self):
        return self._conn.execute(self._sql, self._values)

    async def first(self):
        cur = self._execute()
        row = cur.fetchone()
        if row is None:
            return None
        return dict(zip([d[0] for d in cur.description], row))

    async def run(self):
        cur = self._execute()
        return {"meta": {"changes": cur.rowcount}}


class _FakeD1:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def prepare(self, sql: str) -> _FakeStatement:
        return _FakeStatement(self._conn, sql)


_RUN_HISTORY_DDL = """
CREATE TABLE claw_run_history (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    channel TEXT,
    action TEXT,
    title TEXT,
    status TEXT,
    created_at TEXT,
    updated_at TEXT,
    result_summary TEXT,
    artifact_document_id TEXT,
    artifact_filename TEXT,
    artifact_media_type TEXT,
    conversation_id TEXT,
    workspace_id TEXT
);
"""


def _sqlite_history() -> D1HistoryStore:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.execute(_RUN_HISTORY_DDL)
    return D1HistoryStore(_FakeD1(conn))


def test_history_update_claw_run_status_is_atomically_guarded():
    """#5015r: a late settle can neither flip completed nor null a summary."""
    store = _sqlite_history()

    async def scenario():
        await store.record_claw_run(
            OWNER, RUN_ID, channel="chat", action="txt_read",
            title=PC_DRIVE_TEXT, status="completed", result_summary=RUN_SUMMARY,
        )
        # A late settle racing the verified completion must refuse.
        applied = await store.update_claw_run_status(OWNER, RUN_ID, "failed")
        row = await store.get_claw_run(OWNER, RUN_ID)
        return applied, row

    applied, row = asyncio.run(scenario())
    assert applied is False, "the guarded UPDATE must refuse a completed row"
    assert row["status"] == "completed", "a verified completion is untouchable"
    assert row["result_summary"] == RUN_SUMMARY, "the verified answer survives"

    async def staged_scenario():
        pending = await store.record_claw_run(
            OWNER, "run_pending_1", channel="chat", action="txt_read",
            title=PC_DRIVE_TEXT, status="pending", result_summary=None,
        )
        assert pending is None
        applied = await store.update_claw_run_status(
            OWNER, "run_pending_1", "failed", result_summary=None,
        )
        row = await store.get_claw_run(OWNER, "run_pending_1")
        return applied, row

    applied, row = asyncio.run(staged_scenario())
    assert applied is True
    assert row["status"] == "failed"
