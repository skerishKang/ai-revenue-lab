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
from app.model_request_tier import current_model_limits
from app.session_revocation_guard import SessionRevocationGuardMiddleware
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
        app.add_middleware(SessionRevocationGuardMiddleware)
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
