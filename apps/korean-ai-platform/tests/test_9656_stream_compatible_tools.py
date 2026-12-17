"""#9656: compatible-wire streaming tool calls + refusal reason codes.

Reproduces the production refusal shape locally: a tools-declared stream
request (the PC composer lane shape) against a tools-capable model served
on the OpenAI-compatible wire must reach dispatch and emit the tool call,
instead of dying pre-start with stream_not_supported. The synthetic
fixture mirrors test_streaming_gateway.py's keyless catalog pattern.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot.b14_runtime_config import runtime_config as rcfg
from app.pilot.errors import StreamNotSupported
from app.pilot.stream_gateway import (
    _preview_route_decision,
    _validate_preview_request,
)
from _pilot_lane_paths import by_tail

STREAM_URL = by_tail(("completion" + "s", "stream-preview"))
FIXTURE_PROVIDER_ID = "stream-fixture-9656"
MODEL = f"{FIXTURE_PROVIDER_ID}/synthetic-compatible"
MODEL_UPSTREAM = f"{FIXTURE_PROVIDER_ID}/synthetic-upstream"

PC_TOOL = {"type": "function", "function": {
    "name": "pc_files", "description": "Inspect the requested PC scope.",
    "parameters": {"type": "object", "properties": {"plan": {"type": "string"}}, "required": ["plan"]},
}}


class _ChunkStream(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk

    async def aclose(self):
        self.closed = True


@pytest.fixture(autouse=True)
def _synthetic_compatible_route(monkeypatch):
    from dataclasses import replace

    import app.pilot.catalog as cat
    from app.pilot import platform_secrets as ps

    base = next(iter(cat.CATALOG_BY_ID.values()))
    fixture = replace(
        base, model_id=MODEL, upstream_model=MODEL_UPSTREAM,
        display_name="Synthetic compatible test-only model",
        provider="Fixture Compatible Provider",
        platform_provider_id=FIXTURE_PROVIDER_ID,
        capabilities=frozenset({"chat", "free", "tools"}),
        input_price_usd_per_1m=0.0, output_price_usd_per_1m=0.0,
    )
    spec = ps.PlatformProviderSpec(
        provider_id=FIXTURE_PROVIDER_ID, credential_source=ps.CredentialSource.NONE,
        credential_binding_name="", base_origin="https://stream-fixture.example/v1",
        allowed_hosts=("stream-fixture.example",),
    )
    monkeypatch.setitem(cat.CATALOG_BY_ID, MODEL, fixture)
    monkeypatch.setitem(ps._PLATFORM_PROVIDERS, FIXTURE_PROVIDER_ID, spec)
    monkeypatch.setattr(rcfg, "provider_mode", "live")
    yield


def _client(transport):
    app = create_app()
    app.state.stream_transport = transport
    return TestClient(app)


def _tool_chunks():
    def frame(delta, finish=None):
        payload = {
            "id": "upstream_9656", "model": MODEL_UPSTREAM,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }
        if finish == "tool_calls":
            payload["usage"] = {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7}
        return f"data: {json.dumps(payload)}\n\n".encode()

    return [
        frame({"tool_calls": [{
            "index": 0, "id": "call_9656", "type": "function",
            "function": {"name": "pc_files", "arguments": ""},
        }]}),
        frame({"tool_calls": [{
            "index": 0, "function": {"arguments": "{\"plan\": \"files_list\"}"},
        }]}),
        frame({}, finish="tool_calls"),
        b"data: [DONE]\n\n",
    ]


def _text_chunks(content="목록입니다"):
    first = {
        "id": "upstream_9656", "model": MODEL_UPSTREAM,
        "choices": [{"index": 0, "delta": {"content": content}, "finish_reason": None}],
    }
    finish = {
        "id": "upstream_9656", "model": MODEL_UPSTREAM,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7},
    }
    return [f"data: {json.dumps(first)}\n\n".encode(), f"data: {json.dumps(finish)}\n\n".encode(), b"data: [DONE]\n\n"]


def test_compatible_tools_turn_streams_tool_call_without_refusal():
    """2턴 모양(이전 답 포함) + 도구 선언이 거절되지 않고 도구 호출을 낸다."""
    sent = []
    stream = _ChunkStream(_tool_chunks())

    def handler(request):
        sent.append(request)
        return httpx.Response(200, stream=stream)

    payload = {
        "model": MODEL,
        "messages": [
            {"role": "user", "content": "첫 질문입니다"},
            {"role": "assistant", "content": "첫 답변입니다"},
            {"role": "user", "content": "PC 파일 목록을 읽어 주세요"},
        ],
        "stream": True,
        "tools": [PC_TOOL],
    }
    response = _client(httpx.MockTransport(handler)).post(STREAM_URL, json=payload)
    assert response.status_code == 200, response.text
    assert len(sent) == 1 and stream.closed
    body = json.loads(sent[0].content)
    assert body["tools"][0]["function"]["name"] == "pc_files"
    assert [m["role"] for m in body["messages"]] == ["user", "assistant", "user"]
    assert "event: tool_call" in response.text
    assert '"name":"pc_files"' in response.text.replace(" ", "")
    assert '"finish_reason":"tool_calls"' in response.text.replace(" ", "")


def test_compatible_tools_declared_plain_turn_still_answers_text():
    sent = []

    def handler(request):
        sent.append(request)
        return httpx.Response(200, stream=_ChunkStream(_text_chunks()))

    payload = {
        "model": MODEL,
        "messages": [{"role": "user", "content": "안녕하세요"}],
        "stream": True,
        "tools": [PC_TOOL],
    }
    response = _client(httpx.MockTransport(handler)).post(STREAM_URL, json=payload)
    assert response.status_code == 200, response.text
    assert len(sent) == 1
    assert "목록입니다" in response.text


def test_multimodal_list_content_still_refused_before_dispatch():
    sent = []

    def handler(request):
        sent.append(request)
        return httpx.Response(200, stream=_ChunkStream(_text_chunks()))

    payload = {
        "model": MODEL,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": "사진입니다"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
            ],
        }],
        "stream": True,
    }
    response = _client(httpx.MockTransport(handler)).post(STREAM_URL, json=payload)
    assert response.status_code != 200, response.text
    assert sent == []


def test_stream_not_supported_carries_reason_codes(monkeypatch):
    assert StreamNotSupported().stream_reason == ""

    def refuse_wire(model_id, provider_id=None):
        raise StreamNotSupported()

    monkeypatch.setattr(
        "app.pilot.tool_channel.require_stream_tool_wire", refuse_wire
    )
    payload = {
        "model": MODEL,
        "messages": [{"role": "user", "content": "안녕하세요"}],
        "stream": True,
        "tools": [PC_TOOL],
    }
    with pytest.raises(StreamNotSupported) as caught:
        _validate_preview_request(payload)
    assert caught.value.stream_reason == "tools_wire"

    def fake_route(decision):
        return lambda model_id, opts=None: decision

    from app.pilot import stream_gateway

    auto_decision = SimpleNamespace(
        route_mode="auto", reason_codes=[], eligible_fallback=[], fallback_allowed=False,
    )
    monkeypatch.setattr(stream_gateway.rcore, "resolve_route", fake_route(auto_decision))
    with pytest.raises(StreamNotSupported) as caught2:
        _preview_route_decision(_validate_preview_request({**payload, "tools": []}))
    assert caught2.value.stream_reason == "route_not_manual"

    fallback_decision = SimpleNamespace(
        route_mode="manual", reason_codes=[],
        eligible_fallback=[{"model_id": "other"}], fallback_allowed=False,
    )
    monkeypatch.setattr(stream_gateway.rcore, "resolve_route", fake_route(fallback_decision))
    with pytest.raises(StreamNotSupported) as caught3:
        _preview_route_decision(_validate_preview_request({**payload, "tools": []}))
    assert caught3.value.stream_reason == "fallback_eligible_not_owner"
