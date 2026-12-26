"""#9124: 늦는 PC 작업의 실제 SSE 완료 신호가 처음 실행 번호를 보존한다."""
import asyncio

import pytest

from _support.pc_http_boundary import PC_TEXT, _client, _wire, sse_frames

RUN = "chat_pcq_" + "a" * 32
CONVERSATION = "chat_" + "b" * 32


@pytest.mark.asyncio
async def test_chat_pc_pending_frame_recovers_by_the_same_run_id(monkeypatch):
    app, bridge, store = _wire(monkeypatch)
    started = []

    async def stage(**fields):
        store.staged.append(fields)
        return CONVERSATION

    async def delayed(**fields):
        started.append(fields["session_id"])
        await asyncio.Event().wait()

    monkeypatch.setattr(store, "record_chat_pc_drive_run", stage)
    monkeypatch.setattr(bridge, "start", delayed)
    async with _client(app) as client:
        response = await asyncio.wait_for(client.post(
            "/api/chat/stream", headers={"x-padiem-answer-budget-ms": "1000"},
            json={"messages": [{"role": "user", "content": PC_TEXT}], "pc_run_id": RUN},
        ), timeout=10)
    assert response.status_code == 200, response.text
    assert started == [RUN] == [row["run_id"] for row in store.staged]
    event, done = sse_frames(response.text)[-1]
    assert event == "done"
    assert done["turn_status"] == "in_progress"
    assert done["pc_pending"] is True
    assert done["run_id"] == RUN
    assert done["conversation_id"] == CONVERSATION
