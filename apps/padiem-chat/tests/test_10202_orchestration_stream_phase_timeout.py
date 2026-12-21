"""#10202: /api/orchestration Engine NDJSON uses the /api/chat/stream contract.

After the first visible token only the gap between records bounds the stream;
a reply that keeps arriving is never cut by a total wall. Before the first
token the wait is the #10211 streaming first-token budget (120s by default).
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from padiem_ai_core.tier_limits import MEMBER_LIMITS
from starlette.requests import Request

from app import orchestration_routes as routes
from app.orchestration_stream import (
    STREAM_FIRST_TOKEN_TIMEOUT_ENV,
    STREAM_IDLE_TIMEOUT_ENV,
    ndjson_answer,
    stream_timeout_policy,
)
from app.orchestration_timing import OrchestrationTiming


class _Result:
    def __init__(self, answer: str | None, conversation_id: str | None = "chat_1") -> None:
        self.answer = answer
        self.conversation_id = conversation_id
        self.orchestration = {"events": [], "answer": answer}
        self.decision_status = None
        self.user_text = "안녕"


class _Bridge:
    ready = True

    def __init__(self, records=None, *, delay: float = 0.0, stall: float = 0.0) -> None:
        self.records = records or []
        self.delay = delay
        self.stall = stall
        self.saved = 0
        self.buffered = 0
        self.stream_kwargs: dict | None = None

    async def start_stream(self, **kwargs):
        self.stream_kwargs = kwargs
        if self.delay:
            await asyncio.sleep(self.delay)
        first = True
        for record in self.records:
            if not first and self.stall:
                await asyncio.sleep(self.stall)
            first = False
            yield record

    async def start(self, **kwargs):
        self.buffered += 1
        return _Result("버퍼 완성")

    async def completed(self, result):
        self.saved += 1
        return {"conversation_id": result.conversation_id, "message_id": result.conversation_id}


async def _collect(
    bridge,
    *,
    timeout_seconds=None,
    idle_seconds=None,
    on_incomplete=None,
):
    chunks = [
        chunk
        async for chunk in ndjson_answer(
            bridge=bridge,
            stream_kwargs={},
            buffered_kwargs={},
            timing=OrchestrationTiming(),
            on_completed=bridge.completed,
            timeout_seconds=timeout_seconds,
            idle_seconds=idle_seconds,
            on_incomplete=on_incomplete,
        )
    ]
    return [json.loads(chunk.decode("utf-8")) for chunk in chunks]


def test_default_timings_match_the_chat_stream_contract(monkeypatch):
    monkeypatch.delenv(STREAM_FIRST_TOKEN_TIMEOUT_ENV, raising=False)
    monkeypatch.delenv(STREAM_IDLE_TIMEOUT_ENV, raising=False)
    first, idle = stream_timeout_policy()
    assert first == MEMBER_LIMITS.provider_stream_first_token_seconds == 120.0
    assert idle == MEMBER_LIMITS.provider_idle_seconds == 30.0

    monkeypatch.setenv(STREAM_FIRST_TOKEN_TIMEOUT_ENV, "0.4")
    monkeypatch.setenv(STREAM_IDLE_TIMEOUT_ENV, "0.2")
    assert stream_timeout_policy() == (0.4, 0.2)
    monkeypatch.setenv(STREAM_IDLE_TIMEOUT_ENV, "0")
    assert stream_timeout_policy()[1] == 30.0


def test_meta_frame_is_yielded_before_the_first_token_wait():
    async def exercise():
        bridge = _Bridge(records=[{"result": _Result("답변")}], delay=0.2)
        generator = ndjson_answer(
            bridge=bridge,
            stream_kwargs={},
            buffered_kwargs={},
            timing=OrchestrationTiming(),
            on_completed=bridge.completed,
        )
        first = await generator.__anext__()
        assert json.loads(first) == {"type": "meta", "stream": True}
        # The response headers/meta left before the bridge even waited for a token.
        assert bridge.stream_kwargs is None
        await generator.aclose()

    asyncio.run(exercise())


def test_text_continuing_past_the_first_token_budget_is_never_cut():
    async def exercise():
        records = [
            {"text_delta": {"delta": "첫"}},
            {"text_delta": {"delta": "둘"}},
            {"text_delta": {"delta": "셋"}},
            {"text_delta": {"delta": "넷"}},
            {"text_delta": {"delta": "다섯"}},
            {"result": _Result("첫둘셋넷다섯")},
        ]
        bridge = _Bridge(records=records, stall=0.04)
        frames = await _collect(bridge, timeout_seconds=0.05, idle_seconds=0.2)
        # The whole stream runs well past the 0.05s first-token budget, but
        # each 0.04s gap is inside the idle gap, so every delta arrives.
        assert [frame["type"] for frame in frames] == [
            "meta", "progress", "delta", "delta", "delta", "delta", "delta", "done",
        ]
        assert frames[-1]["done"] is True
        assert bridge.saved == 1
        assert bridge.buffered == 0

    asyncio.run(exercise())


def test_a_stalled_stream_after_the_first_token_ends_with_the_normal_timeout_error():
    async def exercise():
        incomplete = []

        async def record_incomplete(partial, code, started):
            incomplete.append((partial, code, started))
            return {"save_notice": "partial"}

        bridge = _Bridge(
            records=[
                {"text_delta": {"delta": "부분"}},
                {"text_delta": {"delta": "끝"}},
                {"result": _Result("부분끝")},
            ],
            stall=1.0,
        )
        frames = await _collect(
            bridge,
            timeout_seconds=2.0,
            idle_seconds=0.05,
            on_incomplete=record_incomplete,
        )
        assert [frame["type"] for frame in frames] == [
            "meta", "progress", "delta", "error",
        ]
        assert frames[-1] == {
            "type": "error", "code": "upstream_timeout", "save_notice": "partial",
        }
        assert incomplete == [("부분", "upstream_timeout", True)]
        assert bridge.saved == 0
        assert bridge.buffered == 0

    asyncio.run(exercise())


def test_short_request_stays_unchanged():
    async def exercise():
        bridge = _Bridge(
            records=[
                {"text_delta": {"delta": "안"}},
                {"text_delta": {"delta": "녕"}},
                {"result": _Result("안녕")},
            ]
        )
        frames = await _collect(bridge)
        assert [frame["type"] for frame in frames] == [
            "meta", "progress", "delta", "delta", "done",
        ]
        assert [frame["text"] for frame in frames if frame["type"] == "delta"] == ["안", "녕"]
        assert bridge.saved == 1
        assert bridge.buffered == 0

    asyncio.run(exercise())


def test_first_token_wait_env_override_is_used_before_any_token(monkeypatch):
    monkeypatch.setenv(STREAM_FIRST_TOKEN_TIMEOUT_ENV, "0.03")
    monkeypatch.setenv(STREAM_IDLE_TIMEOUT_ENV, "0.2")

    async def exercise():
        bridge = _Bridge(records=[{"text_delta": {"delta": "늦음"}}], delay=0.12)
        frames = await _collect(bridge)
        assert [frame["type"] for frame in frames] == ["meta", "error"]
        assert frames[-1] == {"type": "error", "code": "upstream_timeout"}
        assert bridge.saved == 0

    asyncio.run(exercise())


def _route_request(uid: str = "user_stream"):
    headers = [(b"content-type", b"application/json"), (b"accept", b"application/x-ndjson")]
    request = Request({
        "type": "http", "method": "POST", "path": "/api/orchestration", "headers": headers,
    })
    request.scope["app"] = SimpleNamespace(
        state=SimpleNamespace(
            orchestration_bridge=None,
            orchestration_stream_enabled=True,
            orchestration_stream_users=frozenset(),
            model_first_enabled=False,
            history_store=None,
            usage_gate_enforced=False,
            settings=SimpleNamespace(runtime_mode="mock"),
        )
    )
    request._body = json.dumps(
        {"messages": [{"role": "user", "content": "안녕"}], "tier": "free"}
    ).encode("utf-8")
    return request


def test_ndjson_route_uses_stream_policy_and_forwards_no_total_engine_budget(monkeypatch):
    monkeypatch.setenv(STREAM_FIRST_TOKEN_TIMEOUT_ENV, "120")
    monkeypatch.setenv(STREAM_IDLE_TIMEOUT_ENV, "30")
    bridge = _Bridge(records=[{"result": _Result("엔진 답변", "chat_stream")}])
    monkeypatch.setattr(routes, "_bridge", lambda request: bridge)
    monkeypatch.setattr(routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(routes, "current_user_id", lambda request: "user_stream")
    import app.chat_pc_drive as drive

    async def _no_pc_context(request, *, uid, requested_device_id=None, user_text=None):
        return None

    monkeypatch.setattr(drive, "resolve_chat_pc_stream_context", _no_pc_context)
    seen_kwargs = {}
    real_ndjson_answer = routes.ndjson_answer

    def spy_ndjson(**kwargs):
        seen_kwargs.update(kwargs)
        return real_ndjson_answer(**kwargs)

    monkeypatch.setattr(routes, "ndjson_answer", spy_ndjson)

    async def run():
        request = _route_request()
        request.app.state.orchestration_bridge = bridge
        response = await routes.api_orchestration(request)
        body = b""
        async for chunk in response.body_iterator:
            body += chunk.encode() if isinstance(chunk, str) else chunk
        return [json.loads(line) for line in body.decode("utf-8").splitlines() if line]

    frames = asyncio.run(run())
    assert frames[0] == {"type": "meta", "stream": True}
    assert frames[-1]["type"] == "done"
    assert seen_kwargs["timeout_seconds"] == 120.0
    assert seen_kwargs["idle_seconds"] == 30.0
    # The live stream carries no Engine execution_context.total wall; the
    # one-shot buffered fallback (no token stream yet) keeps the same 120s
    # first-token budget instead of the old 52s total.
    assert "timeout_seconds" not in bridge.stream_kwargs
    assert seen_kwargs["buffered_kwargs"]["timeout_seconds"] == 120.0
    assert bridge.buffered == 0
