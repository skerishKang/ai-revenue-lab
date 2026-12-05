"""#9443: existing queue expiry ends polling without inventing a PC failure.

The queue owns expiry and the executor owns terminal receipts. This read-only
projection never writes a terminal Chat status, preserving late result delivery.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import sqlite3
from types import SimpleNamespace

import pytest

from app import claw_routes
from app.history import D1HistoryStore


OWNER = "owner_test"
RUN = "chat_pcq_" + "b" * 32
CONVERSATION = "chat_" + "c" * 32


class _Queue:
    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.db.execute(
            "CREATE TABLE oracle_mesh_dispatch ("
            "dispatch_id TEXT PRIMARY KEY, user_id TEXT, run_id TEXT, "
            "state TEXT, termination TEXT, nonce_sha256 TEXT, expires_at TEXT)"
        )

    def add(self, *, state="pending", nonce=None, termination=None,
            expired=False, user_id=OWNER, run_id=RUN):
        date = datetime.now(timezone.utc) + timedelta(hours=-1 if expired else 1)
        self.db.execute(
            "INSERT INTO oracle_mesh_dispatch VALUES (?,?,?,?,?,?,?)",
            ("dsp_" + str(self.db.execute(
                "SELECT COUNT(*) FROM oracle_mesh_dispatch"
            ).fetchone()[0]), user_id, run_id, state,
             termination, nonce, date.isoformat()),
        )

    async def _first(self, query, *args):
        cursor = self.db.execute(query, args)
        record = cursor.fetchone()
        return dict(zip((c[0] for c in cursor.description), record)) if record else None

    async def inspect(self, *, user_id=OWNER, run_id=RUN):
        return await D1HistoryStore.get_oracle_mesh_run_open_state(
            self, user_id=user_id, run_id=run_id,
        )


@pytest.mark.parametrize("state,nonce,termination,expired,reason", [
    ("pending", None, None, True, "pc_dispatch_expired"),
    ("pending", "claimed", None, True, "pc_result_unconfirmed"),
    ("failed", "claimed", "no_reply", True, "pc_result_unconfirmed"),
    ("pending", None, None, False, None),
    ("pending", "claimed", None, False, None),
    ("done", "claimed", "exited", True, None),
    ("failed", "claimed", "exited", True, None),
])
async def test_queue_existing_expiry_or_no_reply_is_read_only(
    state, nonce, termination, expired, reason,
):
    queue = _Queue()
    queue.add(state=state, nonce=nonce, termination=termination, expired=expired)
    before = list(queue.db.execute("SELECT * FROM oracle_mesh_dispatch"))
    result = await queue.inspect()
    assert result["result_unconfirmed_reason"] == reason
    assert list(queue.db.execute("SELECT * FROM oracle_mesh_dispatch")) == before


async def test_other_owner_and_multi_command_cannot_close_the_run():
    queue = _Queue()
    queue.add(expired=True)
    assert (await queue.inspect(user_id="someone_else"))["result_unconfirmed_reason"] is None
    queue.add(expired=True)
    assert (await queue.inspect())["result_unconfirmed_reason"] is None


class _History:
    def __init__(self, reason):
        self.reason = reason
        self.status = "pending"
        self.write_count = 0

    async def get_claw_run(self, uid, run_id):
        assert uid == OWNER and run_id == RUN
        return {
            "run_id": RUN, "conversation_id": CONVERSATION,
            "status": self.status, "action": "pc_files_query",
        }

    async def get_oracle_mesh_run_open_state(self, *, user_id, run_id):
        assert user_id == OWNER and run_id == RUN
        return {"result_unconfirmed_reason": self.reason}

    async def get_claw_run_result(self, uid, run_id, cid):
        assert uid == OWNER and run_id == RUN and cid == CONVERSATION
        return {"answer": "드라이브 결과", "answer_source": "pc_command_result"}


@pytest.mark.parametrize("reason", ["pc_dispatch_expired", "pc_result_unconfirmed"])
async def test_owner_read_stops_waiting_without_terminal_write_and_can_complete_later(
    monkeypatch, reason,
):
    monkeypatch.setattr(claw_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(claw_routes, "current_user_id", lambda request: OWNER)
    history = _History(reason)
    request = SimpleNamespace(
        path_params={"run_id": RUN},
        app=SimpleNamespace(state=SimpleNamespace(history_store=history)),
    )
    reply = await claw_routes.claw_pending_result(request)
    assert reply.status_code == 200
    body = json.loads(reply.body)["result"]
    assert body["status"] == "result_unconfirmed"
    assert body["reason"] == reason
    assert "answer" not in body
    assert history.status == "pending" and history.write_count == 0

    # An authenticated late receipt may still finish; an earlier unconfirmed
    # projection was never a persisted terminal failure.
    history.status = "completed"
    reply = await claw_routes.claw_pending_result(request)
    completed = json.loads(reply.body)["result"]
    assert completed["status"] == "completed"
    assert completed["answer_source"] == "pc_command_result"
    assert completed["answer"] == "드라이브 결과"


async def test_unavailable_queue_read_remains_pending(monkeypatch):
    monkeypatch.setattr(claw_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(claw_routes, "current_user_id", lambda request: OWNER)
    history = _History(None)

    async def unavailable(**kwargs):
        raise RuntimeError("queue is temporarily unavailable")

    history.get_oracle_mesh_run_open_state = unavailable
    request = SimpleNamespace(
        path_params={"run_id": RUN},
        app=SimpleNamespace(state=SimpleNamespace(history_store=history)),
    )
    reply = await claw_routes.claw_pending_result(request)
    assert json.loads(reply.body)["result"]["status"] == "pending"
    assert history.write_count == 0
