import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app import member_grade_access
from app.byok_client import (
    CustomProviderClient, CustomProviderError, complete_request_custom, request_custom_client,
)
from app.byok_credentials import CUSTOM_PROVIDERS
from app.request_contract import CustomModelSelection


def request_for(handler, monkeypatch, wire):
    spec = next(p for p in CUSTOM_PROVIDERS.values() if p.wire == wire and p.models_path)
    client = CustomProviderClient(transport=httpx.MockTransport(handler))
    state = SimpleNamespace(
        custom_provider_client=client,
        custom_credential_store=SimpleNamespace(credential=AsyncMock(return_value=("fixture", spec.base_origin))),
    )
    async def verified(request, uid):
        return uid == "verified"

    monkeypatch.setattr(member_grade_access, "is_model_admin", verified)
    monkeypatch.setattr(member_grade_access, "_PC_TOOL_LIMITS_CACHE", {})
    return SimpleNamespace(app=SimpleNamespace(state=state)), spec


@pytest.mark.parametrize("stream", [True, False])
async def test_verified_large_answer_continues_with_usage_and_member_bound_holds(monkeypatch, stream):
    first = "a" * 200_001
    calls = []

    def reply(request):
        data = json.loads(request.content)
        calls.append(request.extensions["timeout"]["read"])
        assert len(calls) <= 3
        last = data["messages"][-1]
        tail = last["content"] != "question"
        if tail:
            assert data["messages"][-2]["content"] == first
        text, finish = ("tail", "stop") if tail else (first, "length")
        usage = {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3}
        if stream:
            frame = {"choices": [{"delta": {"content": text}, "finish_reason": finish}], "usage": usage}
            return httpx.Response(200, text="data: " + json.dumps(frame) + "\n\ndata: [DONE]\n\n")
        return httpx.Response(200, json={
            "choices": [{"message": {"content": text}, "finish_reason": finish}], "usage": usage,
        })

    request, spec = request_for(reply, monkeypatch, "openai-chat")
    # Exercise the route's shared entry point with both wire modes.
    from dataclasses import replace
    monkeypatch.setitem(CUSTOM_PROVIDERS, spec.provider_id, replace(spec, stream_by_default=stream))
    args = dict(selection=CustomModelSelection(spec.provider_id, "fixture"),
                messages=[{"role": "user", "content": "question"}])
    async with asyncio.timeout(5):
        result = await complete_request_custom(request, uid="verified", **args)
        assert result["answer"] == first + "tail"
        assert result["usage"]["total_tokens"] == 6
        with pytest.raises(CustomProviderError) as refused:
            await complete_request_custom(request, uid="member", **args)
    assert refused.value.code == "custom_provider_response_too_large"
    assert calls == [None, None, 120.0]


async def test_list_reads_each_page_only_for_verified_admin(monkeypatch):
    requests = []

    def reply(request):
        cursor = request.url.params.get("pageToken")
        requests.append(cursor)
        assert len(requests) <= 3
        names = range(501) if cursor is None else range(501, 503)
        payload = {"models": [{"name": f"models/item-{n:04}"} for n in names]}
        if cursor is None:
            payload["nextPageToken"] = "next&page"
        return httpx.Response(200, json=payload)

    request, spec = request_for(reply, monkeypatch, "google-generate-content")
    args = dict(provider_id=spec.provider_id, api_key="fixture", endpoint=spec.base_origin)
    async with asyncio.timeout(5):
        admin = await request_custom_client(request, "verified")
        member = await request_custom_client(request, "member")
        assert len((await admin.list_models(**args))["models"]) == 503
        assert len((await member.list_models(**args))["models"]) == 500
    assert requests == [None, "next&page", None]


async def test_stalled_receiver_ends_without_repeating_forever():
    from app.byok_continuation import ContinuationError, answer_segments, next_list_page
    from padiem_ai_core.tier_limits import ADMIN_LIMITS

    first = {"answer": "same", "truncated": True}
    send = AsyncMock(return_value=first)
    async with asyncio.timeout(2):
        with pytest.raises(ContinuationError):
            await answer_segments(send, [], first, ADMIN_LIMITS)
    send.assert_awaited_once()
    with pytest.raises(ContinuationError):
        next_list_page({"nextPageToken": "same"}, "https://example.invalid", {"same"})

async def test_verified_call_keeps_receiver_memory_protection(monkeypatch):
    from app.byok_client import MAX_CUSTOM_RESPONSE_BYTES

    calls = []
    def reply(request):
        calls.append(request)
        assert len(calls) == 1
        return httpx.Response(200, content=b"x" * (MAX_CUSTOM_RESPONSE_BYTES + 1))

    request, spec = request_for(reply, monkeypatch, "google-generate-content")
    async with asyncio.timeout(5):
        client = await request_custom_client(request, "verified")
        with pytest.raises(CustomProviderError) as refused:
            await client.list_models(provider_id=spec.provider_id, api_key="fixture", endpoint=spec.base_origin)
    assert refused.value.code == "custom_provider_response_too_large"

async def test_long_model_and_endpoint_inputs_preserve_validation_for_each_grade(monkeypatch):
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Route
    from app import auth_routes
    from app.byok_credentials import CustomProviderSelectionError, validate_custom_model_id
    from app.byok_endpoint import CustomEndpointError, normalize_custom_endpoint
    from app.session_revocation_guard import SessionRevocationGuardMiddleware

    origin = "https://example.invalid"
    model = "m" * 201
    endpoint = origin + "/" + "p" * 2048
    async def parse(request):
        data = await request.json()
        try:
            value = validate_custom_model_id(data["model"])
            url = normalize_custom_endpoint(data["endpoint"], default_endpoint=origin)
        except (CustomProviderSelectionError, CustomEndpointError):
            return JSONResponse({}, status_code=422)
        return JSONResponse([value, url])

    app = Starlette(routes=[Route("/api/byok/register", parse, methods=["POST"])])
    app.add_middleware(SessionRevocationGuardMiddleware)
    monkeypatch.setattr(auth_routes, "current_user_id", lambda request: request.cookies.get("fixture"))
    monkeypatch.setattr(member_grade_access, "_PC_TOOL_LIMITS_CACHE", {})
    async def verify(request, uid):
        return uid == "verified"
    monkeypatch.setattr(member_grade_access, "is_model_admin", verify)
    async with asyncio.timeout(4), httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="https://test.invalid",
    ) as client:
        for uid, name, url, status in (
            ("verified", model, endpoint, 200), ("member", model, origin, 422),
            ("member", "valid", endpoint, 422), ("member", "m" * 200, origin, 200),
            ("verified", model + "?", origin, 422), ("verified", model, "http://localhost/", 422),
        ):
            response = await client.post("/api/byok/register", headers={"Cookie": "fixture=" + uid},
                                         json={"model": name, "endpoint": url})
            assert response.status_code == status
            if status == 200:
                assert response.json() == [name, url]
