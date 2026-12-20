"""A verified PC result that arrives after its run was already sealed.

The PC turn's own wait window can close first and write its terminal notice
(summary ``pc_result_window_expired``); the Engine may still create the
dispatch afterwards and the PC still returns the verified result. That result
can never be appended (the run carries a different terminal summary), so the
server must close the dispatch and stop the PC instead of parking it for a
503 retry loop.
"""
from __future__ import annotations

import asyncio
import logging

from _support.mesh_dispatch import fixture as mesh_store
from _support.pc_owner_crosscheck import verified_4139_owner  # noqa: F401
from _support.oracle_mesh_read_return_state import (
    OWNER, Request, RUN, SECRET, SHA, TEXT, TEXT_BYTES, History, call,
    intent_body, setup_auth, state,
)
from app import oracle_mesh_read_return_routes as routes
from app.history_errors import HistoryRunTerminal


class SealedRunHistory(History):
    """The run is sealed with the turn's window-expiry notice before the result."""

    sealed = False

    async def get_claw_run(self, user_id, run_id):
        row = await super().get_claw_run(user_id, run_id)
        if row is not None and self.sealed:
            row = {**row, "status": "failed",
                   "result_summary": "pc_result_window_expired"}
        return row

    async def append_local_task_result(self, **fields):
        raise HistoryRunTerminal("claw run already carries a different terminal result")


def _result_body(dispatch_id, nonce):
    return {
        "dispatch_id": dispatch_id, "nonce": nonce,
        "termination": "exited", "exit_code": 0,
        "content_utf8": TEXT, "content_sha256": SHA,
        "content_bytes": len(TEXT_BYTES),
    }


def _create_and_claim(history):
    status, created, _ = call(
        routes.oracle_mesh_read_request,
        Request(intent_body(), state(history=history)),
    )
    assert status == 200, created
    dispatch_id = created["dispatch"]["dispatch_id"]
    poll_status, poll, _ = call(
        routes.oracle_mesh_read_poll,
        Request({}, state(history=history), secret=SECRET),
    )
    assert poll_status == 200 and poll["dispatch"] is not None
    return dispatch_id, poll["dispatch"]["nonce"]


def test_late_result_for_a_sealed_run_closes_the_dispatch_instead_of_parking(
    monkeypatch, caplog,
):
    setup_auth(monkeypatch)
    history = SealedRunHistory()
    dispatch_id, nonce = _create_and_claim(history)
    history.sealed = True
    caplog.set_level(logging.INFO, logger=routes.__name__)

    status, receipt, _ = call(
        routes.oracle_mesh_read_result,
        Request(_result_body(dispatch_id, nonce), state(history=history), secret=SECRET),
    )

    assert status == 200, receipt
    assert receipt["ok"] is True and receipt["appended"] is False
    assert history.rows[dispatch_id]["state"] == "done"
    assert "pc_result stage=not_appended" in caplog.text
    assert "reason=run_terminal" in caplog.text
    assert history.appended == []


def test_the_real_store_names_the_sealed_run_refusal(tmp_path):
    """The real store raises the permanent refusal, not a retryable failure."""
    store, _ = mesh_store(tmp_path)
    asyncio.run(store.record_claw_run(
        user_id=OWNER, run_id=RUN, channel="web", action="pc_drive_query",
        title="PC 드라이브 조회", status="failed",
        result_summary="pc_result_window_expired",
        conversation_id="chat_" + "c" * 32, workspace_id="tenant-ws-1",
    ))
    try:
        asyncio.run(store.append_local_task_result(
            user_id=OWNER, run_id=RUN, message_id="msg_late_result",
            summary="exited/0", content="PC 파일 읽기 결과", status="completed",
        ))
    except HistoryRunTerminal as exc:
        assert "different terminal result" in str(exc)
    else:  # pragma: no cover - the assertion below states the failure
        raise AssertionError("a sealed run must refuse a different terminal result")
    count = asyncio.run(store._first(
        "SELECT COUNT(*) AS n FROM messages WHERE conversation_id=?",
        "chat_" + "c" * 32,
    ))
    assert count["n"] == 0
