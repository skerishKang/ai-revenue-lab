"""Attribution headers on the Core B14 clients.

B14's ledger reads ``x-padiem-client-app`` / ``x-padiem-product`` to attribute
a call (``origin_from_headers`` in the platform). A config that declares them
must put them on the wire for both the completed and the streaming client,
and the post_json bridge must forward them. A config that declares nothing
keeps the exact pre-existing wire shape (no attribution headers), so every
other caller is unchanged.
"""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from padiem_ai_core.b14_execution import (
    B14ChatRequest,
    B14ExecutionClient,
    B14ExecutionConfig,
)
from padiem_ai_core.b14_streaming import B14StreamingClient
from padiem_ai_core.b14_transport import B14PostJSONTransport, B14TransportResponse

BASE_URL = "http://b14.internal"
MODEL = "openrouter/free"


def _request() -> B14ChatRequest:
    return B14ChatRequest(messages=({"role": "user", "content": "hi"},), model=MODEL)


def _completion_body() -> bytes:
    return json.dumps(
        {
            "choices": [{"message": {"role": "assistant", "content": "ok"}}],
            "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
        }
    ).encode("utf-8")


def _sse_frame(content: str) -> bytes:
    payload = {
        "id": "chunk_1",
        "object": "chat.completion.chunk",
        "model": MODEL,
        "choices": [
            {"index": 0, "delta": {"content": content}, "finish_reason": "stop"}
        ],
        "business14": {
            "request_id": "b14req_attribution",
            "route_mode": "manual",
            "selected_provider": "OpenRouter",
            "selected_model": MODEL,
            "selected_upstream_model": MODEL,
            "selected_route_id": f"openrouter:{MODEL}",
            "fallback_used": False,
            "attempt_count": 1,
            "route_evidence_status": "stream_preview",
        },
    }
    return b"data: " + json.dumps(payload).encode("utf-8") + b"\n\n"


def test_config_rejects_values_outside_the_attribution_vocabularies():
    with pytest.raises(ValueError):
        B14ExecutionConfig(BASE_URL, product="unknown")
    with pytest.raises(ValueError):
        B14ExecutionConfig(BASE_URL, product="Chat")  # B14 lowercases, Core refuses ambiguity
    with pytest.raises(ValueError):
        B14ExecutionConfig(BASE_URL, client_app="has space")
    with pytest.raises(ValueError):
        B14ExecutionConfig(BASE_URL, client_app="")
    config = B14ExecutionConfig(BASE_URL, client_app="padiem-chat", product="claw")
    assert config.attribution_headers() == {
        "x-padiem-client-app": "padiem-chat",
        "x-padiem-product": "claw",
    }
    assert B14ExecutionConfig(BASE_URL).attribution_headers() == {}


def test_completed_client_sends_attribution_headers_when_declared():
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update({k.lower(): v for k, v in request.headers.items()})
        return httpx.Response(200, content=_completion_body())

    async def scenario():
        client = B14ExecutionClient(
            B14ExecutionConfig(BASE_URL, client_app="padiem-chat", product="claw"),
            transport=httpx.MockTransport(handler),
        )
        result = await client.execute(_request())
        await client.aclose()
        return result

    result = asyncio.run(scenario())
    assert result.answer == "ok"
    assert seen["x-padiem-client-app"] == "padiem-chat"
    assert seen["x-padiem-product"] == "claw"


def test_completed_client_sends_no_attribution_headers_by_default():
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update({k.lower(): v for k, v in request.headers.items()})
        return httpx.Response(200, content=_completion_body())

    async def scenario():
        client = B14ExecutionClient(
            B14ExecutionConfig(BASE_URL),
            transport=httpx.MockTransport(handler),
        )
        await client.execute(_request())
        await client.aclose()

    asyncio.run(scenario())
    assert "x-padiem-client-app" not in seen
    assert "x-padiem-product" not in seen


def test_streaming_client_sends_attribution_headers_when_declared():
    seen: dict[str, str] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.update({k.lower(): v for k, v in request.headers.items()})
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_sse_frame("hi") + b"data: [DONE]\n\n",
        )

    async def scenario():
        client = B14StreamingClient(
            B14ExecutionConfig(BASE_URL, client_app="padiem-chat", product="chat"),
            transport=httpx.MockTransport(handler),
        )
        return [event async for event in client.stream(_request())]

    events = asyncio.run(scenario())
    assert events[-1].done is True
    assert seen["x-padiem-client-app"] == "padiem-chat"
    assert seen["x-padiem-product"] == "chat"


class _HeadersAwareTransport:
    def __init__(self) -> None:
        self.headers: dict[str, str] | None = None

    async def post_json(self, url, payload, headers=None):
        self.headers = dict(headers or {})
        return B14TransportResponse(status_code=200, body=_completion_body())


class _LegacyTransport:
    """A post_json that predates attribution forwarding."""

    def __init__(self) -> None:
        self.calls = 0

    async def post_json(self, url, payload):
        self.calls += 1
        return B14TransportResponse(status_code=200, body=_completion_body())


def test_post_json_bridge_forwards_attribution_headers():
    aware = _HeadersAwareTransport()

    async def scenario(transport):
        client = B14ExecutionClient(
            B14ExecutionConfig(BASE_URL, client_app="padiem-chat", product="chat"),
            transport=B14PostJSONTransport(transport),
        )
        result = await client.execute(_request())
        await client.aclose()
        return result

    result = asyncio.run(scenario(aware))
    assert result.answer == "ok"
    assert aware.headers == {
        "x-padiem-client-app": "padiem-chat",
        "x-padiem-product": "chat",
    }

    legacy = _LegacyTransport()
    result = asyncio.run(scenario(legacy))
    assert result.answer == "ok"
    assert legacy.calls == 1
