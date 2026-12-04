"""#9124: the browser recovery frame must carry the original run identity."""
from contextlib import asynccontextmanager
from types import SimpleNamespace
import json

import pytest

from app import orchestration_routes
from app.pc_dispatch_wait_window import (
    note_result_still_pending,
    reset_wait_reason,
)


RUN = "chat_pcq_" + "a" * 32
CONVERSATION = "chat_" + "b" * 32


class _ToolStream:
    def __init__(self):
        self.emitted = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.emitted:
            raise StopAsyncIteration
        self.emitted = True
        return SimpleNamespace(
            tool_call=SimpleNamespace(name="files_list"),
            delta_thought=None,
            delta_content=None,
            done=False,
        )

    async def aclose(self):
        pass


@asynccontextmanager
async def _tier(*args, **kwargs):
    yield


@pytest.mark.asyncio
async def test_model_first_pc_pending_frame_recovers_by_the_same_run_id(monkeypatch):
    routes = orchestration_routes

    async def open_stream(*args, **kwargs):
        return _ToolStream()

    async def execute(*args, **kwargs):
        note_result_still_pending(RUN)
        return "?? PC ??? ???? ????.", CONVERSATION

    monkeypatch.setattr(routes, "_model_first_open_stream", open_stream)
    monkeypatch.setattr(routes, "execute_model_first_tool", execute)
    monkeypatch.setattr(routes, "chat_request_tier_context", _tier)
    reset_wait_reason()
    try:
        frames = []
        async for chunk in routes._model_first_ndjson(
            SimpleNamespace(headers={}),
            timing=routes.OrchestrationTiming(),
            raw={"pc_run_id": RUN, "tier": "free"},
            messages=[],
            skill=None,
            policy=SimpleNamespace(model_id="synthetic"),
            context=None,
            tools=(SimpleNamespace(name="files_list"),),
            uid="owner",
            user_text="???? ??",
            conversation_id=None,
            store=None,
            grounding_notice={},
            grounded_evidence=[],
            grounding_context=None,
        ):
            frames.append(json.loads(chunk))
        assert any(item.get("type") == "done" for item in frames), frames
        done = next(item for item in frames if item.get("type") == "done")
        assert done["pc_pending"] is True
        assert done["run_id"] == RUN
        assert done["conversation_id"] == CONVERSATION
        # The existing browser recovery gate needs all three fields.
        from pathlib import Path
        js = (Path(__file__).resolve().parents[1] / "static" / "chat-streaming-module.js")
        source = js.read_text(encoding="utf-8")
        assert 'data.pc_pending === true' in source
        assert 'typeof data.run_id === "string"' in source
        assert 'typeof data.conversation_id === "string"' in source
    finally:
        reset_wait_reason()
