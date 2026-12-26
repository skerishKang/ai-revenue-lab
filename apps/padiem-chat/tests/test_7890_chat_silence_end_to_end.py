"""#7890: PC 응답이 없을 때 채팅의 대기 예산·안내·실패 사유를 확인한다."""
import asyncio

import pytest

from app import chat_pc_drive as drive
from app import pc_dispatch_wait_window as window
from app.orchestration_routes import DEFAULT_ANSWER_BUDGET_MS
from _support.pc_http_boundary import PC_RUN, PC_TEXT, _client, _wire, sse_frames


@pytest.mark.asyncio
async def test_a_silent_pc_turn_has_a_bounded_budget_a_notice_and_a_reason(monkeypatch):
    app, bridge, store = _wire(monkeypatch)
    waits = []
    original = drive.await_pc_dispatch

    async def measure(awaitable, *, wait_seconds):
        waits.append(wait_seconds)
        return await original(awaitable, wait_seconds=wait_seconds)

    async def silent(**fields):
        await asyncio.Event().wait()

    async def failed(**fields):
        return {"failed_dispatch_id": "dispatch_7890"}

    async def no_receipt(**fields):
        return None

    monkeypatch.setattr(drive, "await_pc_dispatch", measure)
    monkeypatch.setattr(bridge, "start", silent)
    monkeypatch.setattr(store, "get_oracle_mesh_run_open_state", failed, raising=False)
    monkeypatch.setattr(store, "get_oracle_mesh_run_correlation", no_receipt, raising=False)
    async with _client(app) as client:
        response = await asyncio.wait_for(client.post(
            "/api/chat/stream", headers={"x-padiem-answer-budget-ms": "1000"},
            json={"messages": [{"role": "user", "content": PC_TEXT}], "pc_run_id": PC_RUN},
        ), timeout=10)
    assert response.status_code == 200, response.text
    assert waits == [1.0]
    assert 0 < waits[0] <= DEFAULT_ANSWER_BUDGET_MS / 1000.0
    frames = sse_frames(response.text)
    assert window.PC_DISPATCH_NO_RESULT_TEXT in "".join(v["delta"] for k, v in frames if k == "delta")
    assert any(k == "progress" and v["kind"] == "tool_failed" for k, v in frames)
    name, done = frames[-1]
    assert name == "done" and done["turn_status"] == "failed"
    assert done["error_code"] == window.PC_DISPATCH_NO_RESULT_CODE
