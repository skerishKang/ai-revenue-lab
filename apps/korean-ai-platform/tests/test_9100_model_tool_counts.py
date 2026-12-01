"""Tool-count limits apply only to the server-verified grade (#9100)."""
from __future__ import annotations

import json
import time

import pytest
from starlette.responses import JSONResponse
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot import gateway
from app.pilot.b14_runtime_config import runtime_config
from app.pilot.service_proof import PROOF_HEADER, PROOF_TIME_HEADER, compute_service_proof
from app.pilot.tool_channel import validate_tools, validate_tool_calls, InvalidToolDeclaration
from padiem_ai_core.b14_execution import B14ChatRequest
from padiem_ai_core.tier_limits import ADMIN_LIMITS, MEMBER_LIMITS, current_model_limits
from padiem_ai_core.tool_channel import (
    ToolChannelError, normalize_tool_definitions, normalize_tool_results, parse_tool_calls,
)
from _pilot_lane_paths import chat_surface


def _tools(n):
    return [
        {"type": "function", "function": {"name": f"tool_{i}", "parameters": {
            "type": "object", "properties": {},
        }}}
        for i in range(n)
    ]


def _calls(n):
    return [
        {"id": f"call_{i}", "type": "function", "function": {
            "name": "tool_0", "arguments": "{}",
        }}
        for i in range(n)
    ]


def _results(n):
    return [
        {"tool_call_id": f"call_{i}", "name": "tool_0", "content": "ok"}
        for i in range(n)
    ]


def _body(n, *, admin=False, calls=0, stream=False):
    body = {
        "model": "fixture/route",
        "messages": [{"role": "user", "content": "test"}],
        "tools": _tools(n),
    }
    if calls:
        body["messages"].extend([
            {"role": "assistant", "content": None, "tool_calls": _calls(calls)},
            *({"role": "tool", "tool_call_id": f"call_{i}", "content": "ok"}
              for i in range(calls)),
        ])
    if admin:
        body["business14"] = {"verified_admin": True, "product_tier": "max"}
    if stream:
        body["stream"] = True
    return body


def _post(client, body, secret=None, *, signed_body=None, path=None):
    data = json.dumps(body).encode()
    headers = {"Content-Type": "application/json"}
    if secret is not None:
        timestamp = str(int(time.time()))
        headers.update({
            PROOF_TIME_HEADER: timestamp,
            PROOF_HEADER: compute_service_proof(secret, timestamp, signed_body or data),
        })
    return client.post(path or chat_surface(), content=data, headers=headers)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(runtime_config, "provider_mode", "live")
    monkeypatch.setenv("B14_PROVIDER_MODE", "live")
    monkeypatch.setattr(gateway, "_is_alpha_model", lambda _model: True)

    async def capture(_request_id, body, **_kwargs):
        row = current_model_limits.get()
        calls = [call for message in body["messages"] for call in message.get("tool_calls", ())]
        return JSONResponse({
            "admin": row is ADMIN_LIMITS,
            "tools": len(body["tools"]),
            "calls": len(calls),
            "routing": body["business14"],
        })

    monkeypatch.setattr(gateway, "_handle_alpha_chat", capture)
    with TestClient(create_app()) as c:
        yield c


@pytest.mark.no_b14_service_proof
def test_proven_admin_reads_all_tools_and_calls_then_member_keeps_previous_count(
    client, b14_service_proof_secret,
):
    n = MEMBER_LIMITS.model_tool_definitions + 1
    calls = MEMBER_LIMITS.model_tool_calls + 1
    admin = _post(client, _body(n, admin=True, calls=calls), b14_service_proof_secret)
    assert admin.status_code == 200, admin.text
    assert admin.json() == {"admin": True, "tools": n, "calls": calls,
                            "routing": {"product_tier": "max"}}

    member = _post(client, _body(MEMBER_LIMITS.model_tool_definitions,
                                 calls=MEMBER_LIMITS.model_tool_calls),
                   b14_service_proof_secret)
    assert member.status_code == 200, member.text
    assert member.json()["admin"] is False
    assert member.json()["tools"] == MEMBER_LIMITS.model_tool_definitions
    assert member.json()["calls"] == MEMBER_LIMITS.model_tool_calls
    assert _post(client, _body(n), b14_service_proof_secret).status_code == 422
    assert _post(client, _body(1, calls=calls), b14_service_proof_secret).status_code == 422


@pytest.mark.no_b14_service_proof
def test_unproven_or_tampered_admin_claim_cannot_raise_the_limit(client, b14_service_proof_secret):
    n = MEMBER_LIMITS.model_tool_definitions + 1
    claimed = _body(n, admin=True)
    assert _post(client, claimed).status_code == 422
    assert _post(client, claimed, b14_service_proof_secret,
                 signed_body=b'{}').status_code == 422
    assert _post(client, _body(1, admin=True)).status_code == 401

    ambiguous = _body(n)
    ambiguous["business14"] = {"verified_admin": "true", "product_tier": "max"}
    assert _post(client, ambiguous, b14_service_proof_secret).status_code == 422


@pytest.mark.no_b14_service_proof
def test_unreadable_admin_proof_keeps_member_row(client, monkeypatch, b14_service_proof_secret):
    async def unavailable(*_args):
        raise RuntimeError("fixture proof lookup failure")
    monkeypatch.setattr("app.pilot.model_tool_limits.service_proof_denial", unavailable)
    assert _post(client, _body(MEMBER_LIMITS.model_tool_definitions + 1, admin=True),
                 b14_service_proof_secret).status_code == 422
    response = _post(client, _body(1, admin=True), b14_service_proof_secret)
    assert response.status_code == 200
    assert response.json()["admin"] is False


def test_core_and_platform_counts_reuse_grade_and_keep_duplicate_validation():
    definitions = _tools(MEMBER_LIMITS.model_tool_definitions + 1)
    calls = _calls(MEMBER_LIMITS.model_tool_calls + 1)
    results = _results(MEMBER_LIMITS.model_tool_results + 1)
    for fn, arg in [(normalize_tool_definitions, definitions), (parse_tool_calls, calls),
                    (normalize_tool_results, results)]:
        with pytest.raises(ToolChannelError):
            fn(arg)
    with pytest.raises(InvalidToolDeclaration):
        validate_tools(definitions)
    with pytest.raises(InvalidToolDeclaration):
        validate_tool_calls(calls, 0)

    token = current_model_limits.set(ADMIN_LIMITS)
    try:
        assert len(normalize_tool_definitions(definitions)) == len(definitions)
        assert len(parse_tool_calls(calls)) == len(calls)
        assert len(normalize_tool_results(results)) == len(results)
        assert len(validate_tools(definitions)) == len(definitions)
        assert len(validate_tool_calls(calls, 0)) == len(calls)
        request = B14ChatRequest(
            model="fixture/route", messages=({"role": "user", "content": "test"},),
            tools=tuple(definitions),
        )
        assert request.to_payload()["business14"]["verified_admin"] is True
        with pytest.raises(ToolChannelError, match="duplicate"):
            parse_tool_calls([calls[0], calls[0]])
        # B14 checks duplicate declarations; response decoders and Core
        # separately check duplicate call IDs. Keep those existing contracts.
        with pytest.raises(InvalidToolDeclaration, match="duplicate"):
            validate_tools([definitions[0], definitions[0]])
        bad = {**calls[0], "id": "invalid id"}
        with pytest.raises(InvalidToolDeclaration, match="safe id"):
            validate_tool_calls([bad], 0)
    finally:
        current_model_limits.reset(token)
    request = B14ChatRequest(model="fixture/route", messages=({"role":"user", "content":"test"},))
    assert "business14" not in request.to_payload()
    assert current_model_limits.get() is MEMBER_LIMITS



@pytest.mark.parametrize("admin", [False, True])
@pytest.mark.parametrize("wire", ["native", "compatible", "responses"])
def test_stream_decoders_keep_member_count_and_accept_full_admin_response(admin, wire):
    from app.pilot.errors import MalformedUpstreamResponse
    from app.pilot.google_provider import _GoogleToolStream
    from app.pilot.platform import _CompatibleToolCollector
    from app.pilot.opencode_go_wire import _GoResponsesToolStream
    from app.pilot.stream_types import StreamEvent

    n = MEMBER_LIMITS.model_tool_calls + 1

    def decode():
        if wire == "native":
            decoder = _GoogleToolStream({"tool_0"}, model_id="fixture/route")
            data = {"candidates": [{"content": {"parts": [
                {"functionCall": {"id": f"call_{i}", "name": "tool_0", "args": {}}}
                for i in range(n)
            ]}, "finishReason": "STOP"}]}
            return decoder.decode(("data: " + json.dumps(data)).encode())
        if wire == "compatible":
            decoder = _CompatibleToolCollector(_tools(1), "auto", "fixture/route")
            chunks = [{**call, "index": i} for i, call in enumerate(_calls(n))]
            data = {"choices": [{"delta": {"tool_calls": chunks}}]}
            return decoder.consume(("data: " + json.dumps(data)).encode(),
                                   StreamEvent(finish_reason="tool_calls"))
        decoder = _GoResponsesToolStream(names=frozenset({"tool_0"}), upstream_model="fixture/route")
        out = []
        for i in range(n):
            payload = {"type": "response.output_item.done", "item": {
                "type": "function_call", "id": f"fc_{i}", "call_id": f"call_{i}",
                "name": "tool_0", "arguments": "{}",
            }}
            out.extend(decoder.decode(payload["type"], payload))
        return out

    token = current_model_limits.set(ADMIN_LIMITS if admin else MEMBER_LIMITS)
    try:
        if admin:
            events = [e.tool_call for e in decode() if e.tool_call is not None]
            assert len(events) == n
            assert [e.index for e in events] == list(range(n))
            assert [e.id for e in events] == [f"call_{i}" for i in range(n)]
        else:
            with pytest.raises(MalformedUpstreamResponse):
                decode()
    finally:
        current_model_limits.reset(token)


@pytest.mark.no_b14_service_proof
def test_signed_grade_is_scoped_through_asgi_stream_and_reset(b14_service_proof_secret):
    from starlette.applications import Starlette
    from starlette.responses import StreamingResponse
    from starlette.routing import Route
    from app.pilot.model_tool_limits import bind_model_tool_limits, ModelToolLimitsMiddleware

    async def endpoint(request):
        await bind_model_tool_limits(request, await request.json())
        async def stream():
            yield b"admin" if current_model_limits.get() is ADMIN_LIMITS else b"member"
        return StreamingResponse(stream())

    app = Starlette(routes=[Route("/fixture", endpoint, methods=["POST"])])
    app.add_middleware(ModelToolLimitsMiddleware)
    with TestClient(app) as c:
        assert _post(c, _body(1, admin=True), b14_service_proof_secret,
                     path="/fixture").text == "admin"
        assert _post(c, _body(1, admin=True), path="/fixture").text == "member"
        assert _post(c, _body(1), b14_service_proof_secret,
                     path="/fixture").text == "member"
