"""Chat's default-turn B14 stream body is the shared B14 contract fixture.

2026-12-17: a default Chat turn (no model chosen) reaches B14 with no ``model``
and ``business14.product_tier`` (#10002). B14's streaming lane refused every
such turn on COM2 while both sides' own unit tests passed, because no test fed
the body Chat really sends into B14's real request handling.

The fixture ``chat_default_turn_stream_bodies.json`` is that body, one per
grade (only the system message text, which carries the server clock, is a
placeholder). B14's ``test_chat_default_turn_stream_contract.py`` runs it
through the real streaming endpoint inside a COM2-shaped request scope. This
test proves Chat still sends exactly it: the real ``B14Client.stream_text_auto``
captured at the HTTP transport. Change either side and one of the two fails.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from app.b14_client import B14Client
from app.config import Settings
from app.model_policy import request_tier_context
from padiem_ai_core.b14_streaming import B14_STREAM_PREVIEW_PATH
from padiem_ai_core.conversation_bounds import (
    ConversationTurnOptions,
    conversation_turn_scope,
)

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "apps/korean-ai-platform/tests/fixtures/chat_default_turn_stream_bodies.json"
CONTRACT = json.loads(FIXTURE.read_text(encoding="utf-8"))
PLACEHOLDER = CONTRACT["system_content_placeholder"]
GRADES = ("free", "plus", "pro", "max", "admin")
MESSAGES = [{"role": "user", "content": "안녕하세요"}]


class _Chunks(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk

    async def aclose(self) -> None:
        pass


def _frame() -> bytes:
    payload = {
        "id": "contract", "object": "chat.completion.chunk", "model": "contract",
        "choices": [{"index": 0, "delta": {"content": "OK"}, "finish_reason": None}],
        "business14": {
            "request_id": "contract", "route_mode": "manual",
            "selected_model": "contract", "selected_route_id": "platform:contract",
            "fallback_used": False, "attempt_count": 1,
        },
    }
    return b"data: " + json.dumps(payload).encode("utf-8") + b"\n\n"


def _capture(grade: str, *, model_override: bool = False) -> dict:
    seen: dict = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"},
            stream=_Chunks([_frame(), b"data: [DONE]\n\n"]),
        )

    client = B14Client(
        Settings(runtime_mode="b14", b14_base_url="https://b14.internal"),
        stream_transport=httpx.MockTransport(handler),
        require_service_binding=True,
    )
    turn = ConversationTurnOptions.parse({
        "grade": grade, "administrator": grade == "admin", "text_length": 5,
        "depth": None, "input_chars": None, "model_override": model_override,
    })

    async def consume() -> None:
        # The grade's default model is what Chat's policy resolves; a default
        # turn still leaves it off the wire so B14 follows its own order.
        with conversation_turn_scope(turn), request_tier_context(
            grade, model_id=f"synthetic/{grade}-default",
        ):
            events = [event async for event in client.stream_text_auto(MESSAGES)]
        assert events and events[-1].done is True

    asyncio.run(consume())
    return seen


def _normalized(body: dict) -> dict:
    copy = json.loads(json.dumps(body))
    assert copy["messages"][0]["role"] == "system"
    copy["messages"][0]["content"] = PLACEHOLDER
    return copy


def test_the_contract_covers_every_grade():
    assert set(CONTRACT["turns"]) == set(GRADES)


@pytest.mark.parametrize("grade", GRADES)
def test_chat_default_turn_body_is_the_b14_contract_fixture(grade):
    seen = _capture(grade)
    assert seen["path"] == B14_STREAM_PREVIEW_PATH
    assert seen["path"] == CONTRACT["turns"][grade]["path"]
    body = _normalized(seen["body"])
    assert "model" not in body
    assert body["business14"]["product_tier"] == grade
    # Any change to what Chat sends must be made in the shared fixture too,
    # which runs B14's contract test against the new body.
    assert body == CONTRACT["turns"][grade]["body"]


@pytest.mark.parametrize("grade", ("free", "admin"))
def test_a_user_chosen_model_is_still_named_with_its_grade(grade):
    body = _capture(grade, model_override=True)["body"]
    assert body["model"] == f"synthetic/{grade}-default"
    assert body["business14"]["product_tier"] == grade
