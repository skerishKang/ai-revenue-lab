import asyncio
from types import SimpleNamespace

import httpx
import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from app import auth_routes, member_grade_access
from app.attachments import AttachmentValidationError, _attachment_items, _safe_name
from app.local_engine_transport import (
    ENGINE_INTERNAL_ORIGIN, ENGINE_ORCHESTRATE_PATH, ENGINE_ORCHESTRATE_STREAM_PATH,
    LocalEngineHttpTransport,
)
from app.model_request_tier import ModelRequestLimitsMiddleware, current_model_limits
from padiem_ai_core.tier_limits import MEMBER_LIMITS


async def test_concurrent_model_requests_keep_their_verified_grade(monkeypatch):
    monkeypatch.setattr(member_grade_access, "_PC_TOOL_LIMITS_CACHE", {})
    monkeypatch.setenv("PADIEM_CHAT_MAX_ATTACHMENTS_PER_MESSAGE", "7")
    async def verify(user_id):
        return user_id == "verified"
    authority = SimpleNamespace(is_google_admin=verify)
    # Substitute only cookie decoding. The lookup itself uses the shared server authority.
    monkeypatch.setattr(auth_routes, "current_user_id", lambda request: request.cookies.get("fixture"))
    seen = {}
    def upstream(request):
        seen[request.headers["case"], request.url.path] = request.extensions["timeout"]["read"]
        return httpx.Response(200, content=b"done")

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream), timeout=3.5) as client:
        engine = LocalEngineHttpTransport("http://localhost:13000", client=client)
        async def model(request):
            user = request.cookies["fixture"]
            await asyncio.sleep(0)
            items = [{} for _ in range(11)]
            try:
                count = len(_attachment_items(items))
            except AttachmentValidationError:
                count = 0
            params = dict(method="POST", headers={"case": user}, body=b"{}")
            await engine.request(url=ENGINE_INTERNAL_ORIGIN + ENGINE_ORCHESTRATE_PATH, **params)
            stream = await engine.stream_request(
                url=ENGINE_INTERNAL_ORIGIN + ENGINE_ORCHESTRATE_STREAM_PATH, **params,
            )
            assert b"".join([part async for part in stream.chunks]) == b"done"
            return JSONResponse([count, len(_safe_name("x" * 121))])

        app = Starlette(routes=[Route("/api/chat", model, methods=["POST"])])
        app.state.b66_member_admin_store = authority
        app.add_middleware(ModelRequestLimitsMiddleware)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="https://test.invalid") as test:
            async def submit(uid):
                return await test.post("/api/chat", headers={"Cookie": "fixture=" + uid},
                                       json={"tier": "admin"})
            async with asyncio.timeout(4):
                admin, member = await asyncio.gather(submit("verified"), submit("member"))
    assert admin.json() == [11, 121]
    assert member.json() == [0, 120]
    for path in (ENGINE_ORCHESTRATE_PATH, ENGINE_ORCHESTRATE_STREAM_PATH):
        assert seen["verified", path] is None
        assert seen["member", path] == 3.5
    assert current_model_limits.get() is MEMBER_LIMITS



async def test_only_server_verified_model_tool_grade_enters_signed_body(monkeypatch):
    from padiem_ai_core.b14_execution import B14ChatRequest
    from padiem_ai_core.tier_limits import MEMBER_LIMITS

    monkeypatch.setattr(member_grade_access, "_PC_TOOL_LIMITS_CACHE", {})
    async def verify(user_id):
        return user_id == "verified"
    monkeypatch.setattr(auth_routes, "current_user_id", lambda request: request.cookies.get("fixture"))

    async def endpoint(request):
        raw = await request.json()
        await asyncio.sleep(0)
        count = MEMBER_LIMITS.model_tool_definitions + 1
        tools = tuple({"type": "function", "function": {
            "name": f"tool_{i}", "parameters": {"type": "object", "properties": {}},
        }} for i in range(count if raw.get("large") else 1))
        try:
            model = B14ChatRequest(model="fixture/route",
                messages=({"role": "user", "content": "test"},), tools=tools)
        except ValueError:
            return JSONResponse({"limited": True}, status_code=422)
        return JSONResponse(model.to_payload())

    app = Starlette(routes=[Route("/api/chat", endpoint, methods=["POST"])])
    app.state.b66_member_admin_store = SimpleNamespace(is_google_admin=verify)
    app.add_middleware(ModelRequestLimitsMiddleware)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="https://test.invalid") as client:
        async def submit(uid, large):
            return await client.post("/api/chat", headers={"Cookie": "fixture=" + uid},
                                     json={"verified_admin": True, "large": large})
        async with asyncio.timeout(4):
            admin, member = await asyncio.gather(submit("verified", True), submit("member", True))
            small_member = await submit("member", False)
    assert admin.status_code == 200
    assert len(admin.json()["tools"]) == MEMBER_LIMITS.model_tool_definitions + 1
    assert admin.json()["business14"]["verified_admin"] is True
    assert member.status_code == 422
    assert small_member.status_code == 200
    assert "business14" not in small_member.json()
    assert current_model_limits.get() is MEMBER_LIMITS
