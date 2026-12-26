"""A missing or incomplete error is not permission to replay a document answer."""
import asyncio
import json
import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from app.pilot import catalog, google_provider, opencode_go_wire as go, platform, reasoning_policy
from app.pilot.errors import UpstreamClientError, UpstreamResponseTooLarge, UpstreamTimeout, request_refusal_fields
from app.pilot.router_core import is_error_fallback_allowed
from app.pilot.user_credential import UserCredential


PRIVATE = "private-refusal-only"
MESSAGES = [{"role": "user", "content": "synthetic"}]


class Broken(httpx.AsyncByteStream):
    def __init__(self, error_type: type[httpx.TransportError] = httpx.ReadError):
        self.error_type = error_type

    async def __aiter__(self):
        yield b'{"error":{"message":"partial"}}'
        raise self.error_type("interrupted")


async def dispatch(route, monkeypatch, transport):
    common: dict[str, Any] = dict(messages=MESSAGES, transport=transport)
    args: dict[str, Any]
    if route.startswith("go"):
        monkeypatch.setattr(go, "_authorization_gate", lambda *_: None)
        monkeypatch.setattr(go, "_authenticated_headers", AsyncMock(return_value={}))
        monkeypatch.setattr(go, "_go_url", lambda _: "https://example.test/answer")
        monkeypatch.setattr(go, "prepare_go_request", lambda **kw: ("responses", {}, {}))
        args = dict(common, model_id="fixture", upstream_model="fixture", session_id=None)
        if route == "go":
            await go.call_go_model(**args)
        else:
            await anext(go.stream_go_model(**args))
        return
    if route.startswith("user"):
        credential = UserCredential("fixture", "sample", "https://example.test", ("example.test",),
                                    "chat/completions", "synthetic-only")
        if route == "user":
            await platform.call_user_credential_chat_completions(credential=credential, **common)
        else:
            await anext(platform.stream_user_credential_chat_completions(credential=credential, **common))
        return
    monkeypatch.setattr(platform, "_request_headers", lambda *a, **kw: {"Authorization": "Bearer fixture"})
    monkeypatch.setattr(platform, "_require_free_candidate_excluded", lambda *a, **kw: None)
    monkeypatch.setattr(platform, "_require_owner_allowed_live_model", lambda *a, **kw: None)
    monkeypatch.setattr(reasoning_policy, "thought_summary_enabled_for_model", lambda _: route == "native-summary")
    monkeypatch.setattr(reasoning_policy, "reasoning_effort_for_model",
                        lambda _: "low" if route.startswith("option-") else None)
    if route.startswith("native"):
        spec = SimpleNamespace(provider_id=google_provider.GOOGLE_PROVIDER_ID,
                               base_origin=google_provider.GOOGLE_BASE_ORIGIN, credential_binding_name="FIXTURE")
    else:
        spec = SimpleNamespace(provider_id="fixture", base_origin="https://example.test", credential_binding_name="FIXTURE")
    model = SimpleNamespace(platform_provider_id=spec.provider_id, upstream_model="fixture")
    monkeypatch.setattr(catalog, "get_catalog_by_id", lambda _: model)
    monkeypatch.setattr(platform, "_require_spec", lambda _: spec)
    args = dict(common, model_id="fixture", upstream_model="fixture", provider="fixture",
                platform_provider_id=spec.provider_id)
    if route == "native":
        await anext(google_provider.stream_google_tool_calls(
            model_id="fixture", upstream_model="fixture", spec=spec, tools=None, **common))
    elif route in ("native-summary", "native-first"):
        await anext(platform.stream_platform_chat_completions(native_plain_first=route == "native-first", **args))
    elif route in ("plain", "option-plain", "option-budget"):
        await platform.call_platform_chat_completions(**args)
    else:
        await anext(platform.stream_platform_chat_completions(**args))


@pytest.mark.parametrize("route", ["go", "go-stream", "user", "user-stream", "native", "native-summary",
                                   "native-first", "option-budget",
                                   "plain", "plain-stream", "option-stream", "option-plain"])
@pytest.mark.parametrize(("status", "kind"), [
    (400, "quota"), (413, "quota"), (400, "size"), (413, "size"), (400, "broken"),
    (400, "quota_option"), (400, "empty"), (413, "malformed"), (400, "invalid-utf8"),
    (400, "quota_string"), (413, "quota_string"), (400, "quota_normalized"),
])
async def test_transport_classification(monkeypatch, caplog, route, status, kind):
    monkeypatch.setenv("B14_PROVIDER_MODE", "live")
    calls = []

    def respond(request):
        calls.append(request.method)
        if route == "option-budget" and len(calls) == 1:
            return httpx.Response(200, json={"choices": [{"finish_reason": "length",
                                                        "message": {"role": "assistant", "content": ""}}]})
        if kind == "broken":
            return httpx.Response(status, stream=Broken())
        if kind == "empty":
            return httpx.Response(status, content=b"")
        if kind == "malformed":
            return httpx.Response(status, content=b'{"error":')
        if kind == "invalid-utf8":
            return httpx.Response(status, content=b'{"error":{"message":"\xff"}}')
        if kind == "quota_normalized":
            return httpx.Response(status, json={"error": " QUOTA_EXCEEDED "})
        if kind == "quota_string":
            return httpx.Response(status, json={"error": "insufficient_quota"})
        code = "context_length_exceeded" if kind == "size" else "insufficient_quota"
        message = PRIVATE + " reasoning_effort stream_options" if kind == "quota_option" else PRIVATE
        return httpx.Response(status, json={"error": {"code": code, "message": message}})

    with caplog.at_level(logging.WARNING), pytest.raises(UpstreamClientError) as caught:
        await asyncio.wait_for(dispatch(route, monkeypatch, httpx.MockTransport(respond)), timeout=10)
    error = caught.value
    assert error.code == "upstream_client_error" and error.status_code == 502
    assert is_error_fallback_allowed(error.code, reason=error.reason)
    if kind.startswith("quota"):
        assert error.reason == "upstream_insufficient_quota"
    assert request_refusal_fields(error) == ({"request_rejected": True} if kind == "size" else {})
    if route.startswith("go"):
        assert go.log_go_vendor_error(logging.getLogger(__name__), error, request_id="test",
                                      request_path="/answer", attempt=1, fallback=False)
    assert PRIVATE not in caplog.text and PRIVATE not in json.dumps(error.to_dict())
    # A pre-existing budget or compatible-wire attempt precedes the final
    # refusal. No wire or option replay follows a quota or unknown refusal.
    compatibility = kind == "size" and (
        route in ("native-summary", "native-first") or (route == "option-stream" and status == 400)
    )
    assert calls == ["POST"] * (2 if route == "option-budget" or compatibility else 1)


@pytest.mark.parametrize("status", [400, 413, 503])
@pytest.mark.parametrize(("error_type", "code", "public_status"), [
    (UpstreamResponseTooLarge, "upstream_response_too_large", 502),
    (UpstreamTimeout, "upstream_timeout", 504),
])
async def test_native_error_body_failure(monkeypatch, status, error_type, code, public_status):
    monkeypatch.setenv("B14_PROVIDER_MODE", "live")
    calls = []

    def respond(request):
        calls.append(request.url.path)
        if error_type is UpstreamTimeout:
            return httpx.Response(status, stream=Broken(httpx.ReadTimeout))
        return httpx.Response(status, headers={"Content-Length": str(platform.MAX_RESPONSE_BYTES + 1)})

    with pytest.raises(error_type) as caught:
        await asyncio.wait_for(dispatch("native-first", monkeypatch, httpx.MockTransport(respond)), timeout=10)
    error = caught.value
    assert error.code == code and error.status_code == public_status
    assert is_error_fallback_allowed(error.code)
    assert request_refusal_fields(error) == {}
    if error_type is UpstreamTimeout:
        assert error.timeout_phase == "read"
    assert len(calls) == (2 if status == 503 else 1)
    assert calls[0].endswith(":streamGenerateContent")
    if status == 503:
        assert calls[1].endswith("/chat/completions")


@pytest.mark.parametrize("route", ["go", "go-stream"])
async def test_incomplete_prefix_is_not_a_readable_rejection(monkeypatch, route):
    body = b'{"code":"invalid_request_error"}'.ljust(go._VENDOR_BODY_BYTES) + b'{}'
    transport = httpx.MockTransport(lambda _: httpx.Response(400, content=body))
    with pytest.raises(UpstreamClientError) as caught:
        await asyncio.wait_for(dispatch(route, monkeypatch, transport), timeout=10)
    assert request_refusal_fields(caught.value) == {}
