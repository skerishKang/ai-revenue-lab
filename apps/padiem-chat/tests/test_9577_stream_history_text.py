"""Second-turn B14 history carries the visible answer, never provider fragments."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from app.b14_client import B14Client, _messages_for_b14
from app.config import Settings
from padiem_ai_core.conversation_bounds import (
    ConversationTurnOptions,
    conversation_turn_scope,
)


MODEL = "test/route"
VISIBLE_ANSWER = "첫 답변의 보이는 첫 부분입니다.보이는 둘째 부분입니다."
STRUCTURED_FIRST_ANSWER = [
    {"type": "thinking", "thinking": "내부 추론은 다음 턴에 복제하지 않습니다."},
    {"type": "output_text", "text": "첫 답변의 보이는 첫 부분입니다."},
    {"type": "evidence", "text": "근거 조각도 답변 본문으로 승격하지 않습니다."},
    {"type": "text", "text": "보이는 둘째 부분입니다."},
    {"type": "reasoning", "summary": [{"type": "summary_text", "text": "생각 요약"}]},
]


class ChunkStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]):
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk


def _answer_frame() -> bytes:
    payload = {
        "id": "second_turn_test",
        "object": "chat.completion.chunk",
        "model": MODEL,
        "choices": [{"index": 0, "delta": {"content": "후속 답변"}, "finish_reason": None}],
        "business14": {
            "request_id": "second_turn_test",
            "route_mode": "manual",
            "selected_provider": "test",
            "selected_model": MODEL,
            "selected_upstream_model": MODEL,
            "selected_route_id": "test:route",
            "fallback_used": False,
            "attempt_count": 1,
            "route_evidence_status": "stream_preview",
        },
    }
    return b"data: " + json.dumps(payload, ensure_ascii=False).encode("utf-8") + b"\n\n"


class FakeB14StreamGateway:
    """The existing preview text guard, without model/provider dispatch."""

    def __init__(self):
        self.content_types: list[list[str]] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        messages = payload.get("messages", [])
        self.content_types.append([type(message.get("content")).__name__ for message in messages])
        unsupported = any(
            not isinstance(message.get("content"), str)
            and not (message.get("role") == "assistant" and message.get("tool_calls"))
            for message in messages
        )
        if unsupported:
            return httpx.Response(400, json={"error": {"code": "stream_not_supported"}})
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=ChunkStream([_answer_frame(), b"data: [DONE]\n\n"]),
        )


@pytest.mark.parametrize("depth", ["normal", "deep"])
@pytest.mark.parametrize("web_search", [False, True])
def test_second_turn_sends_visible_text_for_depth_and_search(depth, web_search):
    """Turn one's structured response is projected before turn two streams."""
    second_turn = [
        {"role": "user", "content": "첫 질문"},
        {
            "role": "assistant",
            "content": STRUCTURED_FIRST_ANSWER,
            "reasoning_content": "내부 필드도 다음 호출에서 제외합니다.",
        },
        {"role": "user", "content": "후속 질문"},
    ]
    fake = FakeB14StreamGateway()
    client = B14Client(
        Settings(runtime_mode="b14", b14_base_url="https://b14.internal"),
        stream_transport=httpx.MockTransport(fake),
    )
    options = ConversationTurnOptions(
        grade="admin", administrator=True, text_length=4, depth=depth,
    )

    async def scenario():
        with conversation_turn_scope(options):
            return [
                event
                async for event in client.stream_text_preview(
                    second_turn,
                    model=MODEL,
                    additional_system_context="검색으로 확인한 근거" if web_search else None,
                )
            ]

    events = asyncio.run(scenario())
    assert events[0].delta_content == "후속 답변"
    assert events[-1].done is True
    assert fake.content_types == [["str", "str", "str", "str"]]


def test_thought_only_assistant_is_omitted_not_sent_as_empty_or_raw_content():
    messages = [
        {"role": "user", "content": "첫 질문"},
        {"role": "assistant", "content": [{"type": "thinking", "thinking": "내부 생각"}]},
        {"role": "user", "content": "후속 질문"},
    ]
    normalized = _messages_for_b14(messages)
    assert [message["role"] for message in normalized] == ["user", "user"]
    assert all(isinstance(message["content"], str) for message in normalized)


def test_native_tool_call_turn_is_preserved_while_its_text_is_projected():
    calls = [{
        "id": "call_test",
        "type": "function",
        "function": {"name": "lookup", "arguments": "{}"},
    }]
    messages = [
        {
            "role": "assistant",
            "content": [{"type": "text", "text": "도구를 확인하겠습니다."}],
            "tool_calls": calls,
        },
        {"role": "tool", "tool_call_id": "call_test", "content": "도구 결과"},
        {"role": "user", "content": "후속 질문"},
    ]
    normalized = _messages_for_b14(messages)
    assert normalized[0] == {
        "role": "assistant", "content": "도구를 확인하겠습니다.", "tool_calls": calls,
    }
    assert normalized[1] == messages[1]


def test_un_normalized_mutation_control_receives_stream_not_supported():
    """Removing the projection restores the exact B14 preview rejection."""
    fake = FakeB14StreamGateway()
    raw_second_turn = {
        "stream": True,
        "messages": [
            {"role": "user", "content": "첫 질문"},
            {"role": "assistant", "content": STRUCTURED_FIRST_ANSWER},
            {"role": "user", "content": "후속 질문"},
        ],
    }
    response = asyncio.run(fake(httpx.Request("POST", "https://b14.internal", json=raw_second_turn)))
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "stream_not_supported"
    assert fake.content_types == [["str", "list", "str"]]
