"""#9100 remaining: approval handoff size follows the verified grade."""
import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

import padiem_ai_core.pc_tool_limits as pc_tool_limits
import padiem_ai_core.tier_limits as tier_limits
from app import member_grade_access
from app.history import D1HistoryStore, HistoryError
from app.history_grade_binding import bind_history_grade
from _support.b66_conversation_isolation import D1Sqlite, OWNER, OTHER_OWNER, setup_database

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=10))


def _store(monkeypatch):
    db = setup_database()
    for migration in ("016_claw_approval_handoff.sql", "017_claw_approval_handoff_consumption.sql"):
        db.executescript((MIGRATIONS / migration).read_text(encoding="utf-8"))
    store = D1HistoryStore(D1Sqlite(db))
    async def is_admin(_request, user_id):
        return user_id == OWNER
    monkeypatch.setattr(member_grade_access, "is_model_admin", is_admin)
    monkeypatch.setattr(member_grade_access, "_PC_TOOL_LIMITS_CACHE", {})
    bind_history_grade(SimpleNamespace(state=SimpleNamespace(history_store=store)), store)
    return db, store


def _trusted(size: int = 33_000) -> dict:
    return {
        "app_id": "b62-padiem-chat",
        "messages": [{"role": "user", "content": "X" * size}],
        "session_id": "session-1",
    }


def test_handoff_size_follows_verified_grade(monkeypatch):
    db, store = _store(monkeypatch)
    trusted = _trusted()
    async def record(user_id, run_id):
        await store.record_claw_approval_handoff(
            user_id=user_id,
            run_id=run_id,
            continuation_ref="cont_" + run_id,
            pause_id="pause_" + run_id,
            pause_expires_at="2099-01-01T00:00:00Z",
            trusted_request=trusted,
        )
    async def scenario():
        await record(OWNER, "run_admin")
        loaded = await store.load_claw_approval_handoff(OWNER, "run_admin")
        assert loaded["trusted_request"]["messages"][0]["content"] == "X" * 33_000

        with pytest.raises(HistoryError, match="bounded handoff size"):
            await record(OTHER_OWNER, "run_member")

        async def copied(_owner):
            return replace(pc_tool_limits.ADMIN_LIMITS)
        store._verified_pc_limits_for_owner = copied
        with pytest.raises(HistoryError, match="bounded handoff size"):
            await record(OWNER, "run_failed")
        assert await store.load_claw_approval_handoff(OWNER, "run_admin") is None
        assert tier_limits.MEMBER_LIMITS.claw_handoff_trusted_request_chars == 32_000
    try:
        _run(scenario())
    finally:
        db.close()
