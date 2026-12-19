"""#9672 stage 2: a Chat dispatch carries the shared preinstruction exactly once.

Chat used to add its own copy of the preinstruction and Core added another, so every Chat system
message carried the server clock and the response policy twice. Core now composes it once; the Chat
client only names its clock. No model is called: the B14 side is an in-memory transport that records
the request, and every assertion reads the system message it received.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

import httpx
import pytest

from app.auto_grounding import AutoGroundingService
from app.b14_client import B14Client, PADIEM_IDENTITY_INSTRUCTION
from app.config import Settings
from app.evidence import Evidence
from app.grounding import GroundedChatService
from app.main import create_app
import app.model_policy as model_policy_module
from app.model_policy import DEFAULT_B14_MODEL_ID
from padiem_ai_core.dispatch_preinstruction import PREINSTRUCTION_VERSION
from padiem_ai_core.tool_channel import ToolDefinition

CURRENT = [{"role": "user", "content": "오늘 공개된 AI 정책을 찾아서 알려줘"}]
STABLE = [{"role": "user", "content": "중력의 원리를 쉽게 설명해줘"}]
OFFICIAL_RULE = "출처가 여럿이면 공식·기관 자료를 먼저 쓰세요."
SAMPLE = datetime(2026, 10, 12, 15, 0, 0, tzinfo=timezone.utc)
SAMPLE_TEXT = "2026-10-13(화) 00:00:00 KST (UTC+09:00)"
WIRE_MODEL = "test-fixture/once-route"


@pytest.fixture(autouse=True)
def _signed_in_chat(monkeypatch):
    from app import chat_routes

    monkeypatch.setattr(chat_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(chat_routes, "current_user_id", lambda request: "usr_" + "7" * 32)


@pytest.fixture(autouse=True)
def _selected_model(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        model_policy_module, "EXECUTABLE_B14_MODEL_IDS", frozenset({DEFAULT_B14_MODEL_ID})
    )


class _Provider:
    async def search(self, query: str, limit: int = 5):
        return [
            Evidence(
                id=f"auto_{index}",
                title=f"Verified source {index}",
                url=f"https://example.com/source/{index}",
                snippet=f"Verified current fact {index}",
                retrieved_at="2026-09-01T00:00:00Z",
                provider="test",
                source_type="search",
            )
            for index in range(1, limit + 1)
        ]

    async def fetch(self, url: str):
        raise AssertionError("an automatic simple search must not fetch pages")


def _answer_payload() -> dict:
    return {
        "choices": [{"message": {"role": "assistant", "content": "답변입니다."}}],
        "business14": {
            "request_id": "b14req_9672",
            "route_mode": "manual",
            "selected_model": DEFAULT_B14_MODEL_ID,
            "selected_provider": "Poolside",
        },
    }


async def _chat_turn_system(messages: list[dict]) -> str:
    seen: list[dict] = []

    async def b14_handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=_answer_payload())

    app = create_app(
        Settings(runtime_mode="b14", b14_base_url="https://b14.example", web_provider="mock"),
        transport=httpx.MockTransport(b14_handler),
    )
    provider = _Provider()
    app.state.web_provider = provider
    app.state.grounded_chat = GroundedChatService(app.state.b14_client, provider)
    app.state.auto_grounding = AutoGroundingService(provider)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/chat", json={"messages": messages})
    assert response.status_code == 200
    assert len(seen) == 1, "the in-memory transport must be the only responder"
    return _only_system(seen[0])


def _only_system(payload: dict) -> str:
    system = [m["content"] for m in payload["messages"] if m["role"] == "system"]
    assert len(system) == 1
    return system[0]


@pytest.mark.asyncio
async def test_a_plain_chat_turn_carries_the_preinstruction_once_and_first() -> None:
    system = await _chat_turn_system(STABLE)

    assert system.count(PREINSTRUCTION_VERSION) == 1
    assert system.count("서버 기준 현재 시각:") == 1
    assert system.startswith(f"[PADIEM 공통 사전지침 {PREINSTRUCTION_VERSION}]")
    assert system.index(PREINSTRUCTION_VERSION) < system.index("당신은 PADIEM Chat")


@pytest.mark.asyncio
async def test_a_searched_chat_turn_carries_it_once_then_the_grounding_rules_once() -> None:
    system = await _chat_turn_system(CURRENT)

    assert system.count(PREINSTRUCTION_VERSION) == 1
    assert system.count("웹 근거 사용 규칙") == 1
    assert system.count(OFFICIAL_RULE) == 1
    assert system.index(PREINSTRUCTION_VERSION) < system.index("당신은 PADIEM Chat") < system.index("웹 근거 사용 규칙")


class _Binding:
    """In-memory B14 gateway for the completed lane. Records, never connects."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def post_json(self, url, payload):
        self.calls.append(payload)
        return 200, json.dumps({
            "choices": [{"message": {"role": "assistant", "content": "{}"}}],
            "business14": {"route_mode": "manual", "selected_model": WIRE_MODEL},
        }).encode()


def _client(**kwargs) -> B14Client:
    settings = Settings(runtime_mode="b14", b14_base_url="https://b14.internal", live_enabled=True)
    return B14Client(settings, **kwargs)


def test_the_b66_quote_and_dialogue_dispatches_carry_it_once_with_the_clients_clock() -> None:
    binding = _Binding()
    client = _client(service_transport=binding, dispatch_wall_clock=lambda: SAMPLE)

    asyncio.run(client.complete_registered_quote_model(
        [{"role": "user", "content": "배관 100미터"}], model=WIRE_MODEL,
        additional_system_context="EXTRACTION PROMPT",
    ))
    asyncio.run(client.complete_registered_b66_chat_model(
        [{"role": "user", "content": "안녕"}], model=WIRE_MODEL,
    ))

    assert len(binding.calls) == 2, "the in-memory binding must be the only responder"
    for payload in binding.calls:
        system = _only_system(payload)
        assert system.count(PREINSTRUCTION_VERSION) == 1
        assert system.count(SAMPLE_TEXT) == 1
    quote = _only_system(binding.calls[0])
    assert quote.index(SAMPLE_TEXT) < quote.index("EXTRACTION PROMPT")


def _stream_system(**stream_options) -> str:
    seen: list[dict] = []
    frame = b"data: " + json.dumps({
        "id": "once_stream",
        "object": "chat.completion.chunk",
        "model": WIRE_MODEL,
        "choices": [{"index": 0, "delta": {"content": "네"}, "finish_reason": None}],
        "business14": {
            "request_id": "once_route", "route_mode": "auto", "selected_provider": "p",
            "selected_model": WIRE_MODEL, "selected_upstream_model": WIRE_MODEL,
            "selected_route_id": f"platform:{WIRE_MODEL}", "reason_codes": ["manual_selection"],
            "fallback_used": False, "attempt_count": 1, "route_evidence_status": "live_streaming_router_preview",
        },
    }).encode() + b"\n\n"

    class _Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield frame
            yield b"data: [DONE]\n\n"

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_Stream())

    client = _client(
        stream_transport=httpx.MockTransport(handler), require_service_binding=True,
        dispatch_wall_clock=lambda: SAMPLE,
    )

    async def scenario() -> None:
        async for _ in client.stream_text_auto(
            [{"role": "user", "content": "오늘이 언제지?"}],
            additional_system_context="PROJECT CONTEXT", **stream_options,
        ):
            pass

    asyncio.run(scenario())
    assert len(seen) == 1, "the in-memory transport must be the only responder"
    return _only_system(seen[0])


def test_a_streamed_turn_carries_it_once_with_the_clients_clock_before_the_project_context() -> None:
    system = _stream_system()

    assert system.count(PREINSTRUCTION_VERSION) == 1
    assert system.count(SAMPLE_TEXT) == 1
    assert system.index(SAMPLE_TEXT) < system.index(PADIEM_IDENTITY_INSTRUCTION[:12]) < system.index("PROJECT CONTEXT")


def test_a_turn_with_tools_carries_it_once_before_the_tool_rules() -> None:
    system = _stream_system(tools=(ToolDefinition(name="pc_read", description="read a file"),))

    assert system.count(PREINSTRUCTION_VERSION) == 1
    assert system.count("[Tool rules]") == 1
    assert system.index(PREINSTRUCTION_VERSION) < system.index("PROJECT CONTEXT") < system.index("[Tool rules]")
