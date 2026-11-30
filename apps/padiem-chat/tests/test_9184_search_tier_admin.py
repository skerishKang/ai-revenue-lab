"""#9184 C: only server-verified Chat admin is allowed the unbounded Core row."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from starlette.requests import Request
from starlette.responses import JSONResponse

from app.grounding import GroundedChatService
from app.member_grade_access import selected_admin_denial
from app.model_policy import request_tier_context
from padiem_ai_core.tier_limits import ADMIN_LIMITS, MEMBER_LIMITS


class AdminStore:
    def __init__(self, valid: bool):
        self.valid = valid
    async def is_google_admin(self, user_id):
        return self.valid


def fake_request(valid):
    app = SimpleNamespace(state=SimpleNamespace(
        b66_member_admin_store=AdminStore(valid),
        settings=SimpleNamespace(runtime_mode="b14"),
    ))
    return Request({
        "type": "http", "method": "POST", "path": "/api/chat",
        "headers": [], "app": app,
    })


def test_admin_selection_requires_existing_server_admin_verification():
    denied = asyncio.run(selected_admin_denial(fake_request(False), "member-id"))
    assert isinstance(denied, JSONResponse)
    assert denied.status_code == 403
    assert asyncio.run(selected_admin_denial(fake_request(True), "admin-id")) is None
    service = GroundedChatService(object(), object())
    runtime, limits, _ = service._request_search_runtime()
    assert limits is MEMBER_LIMITS
    assert runtime._policy.max_simple_sources == 5
    with request_tier_context("admin"):
        runtime, limits, planner = service._request_search_runtime()
        assert limits is ADMIN_LIMITS
        assert runtime._policy.max_simple_sources is None
        assert runtime._policy.max_research_queries is None
        assert runtime._policy.max_research_sources is None
        assert runtime._policy.max_page_fetches is None
        assert runtime._policy.max_evidence_snippet_chars is None
        assert "3개 이하" not in planner.system_instruction
    runtime, limits, _ = service._request_search_runtime()
    assert limits is MEMBER_LIMITS
    assert runtime._policy.max_simple_sources == 5


def test_every_nonadmin_chat_grade_keeps_member_limit_row():
    service = GroundedChatService(object(), object())
    for tier in (None, "free", "plus", "pro", "max"):
        with request_tier_context(tier):
            _, limits, skill = service._request_search_runtime()
            assert limits is MEMBER_LIMITS
            assert "3개 이하" in skill.system_instruction


def test_real_chat_to_core_search_tier_forwarding_has_no_admin_result_cut():
    from app.task_modes import get_task_mode
    from app.tool_presentations import get_tool_presentation
    from padiem_ai_core import Evidence

    class Provider:
        def __init__(self):
            self.calls = []

        async def search(self, query, limit=5):
            self.calls.append(limit)
            amount = 14 if limit is None else limit
            return [
                Evidence(
                    id=f"source-{i}", title=f"삼성전자 주가 자료 {i}",
                    url=f"https://example.com/stock/{i}",
                    snippet=f"삼성전자 주가 근거 {i}",
                    retrieved_at="2026-11-30T12:40:00+09:00",
                    provider="mock", source_type="search",
                )
                for i in range(amount)
            ]

        async def fetch(self, url):
            raise AssertionError("web fetch is not part of simple search")

    class Client:
        async def complete(self, *args, **kwargs):
            return {"answer": "mock grounded synthesis"}

    provider = Provider()
    service = GroundedChatService(Client(), provider)
    kwargs = dict(
        messages=[{"role": "user", "content": "삼성전자 주가"}],
        skill=get_task_mode("plan"),
        tool=get_tool_presentation("web_search"),
        tool_input="삼성전자 주가",
    )

    member = asyncio.run(service.complete(**kwargs))
    assert len(member["evidence"]) == 5
    with request_tier_context("admin"):
        admin = asyncio.run(service.complete(**kwargs))
    assert len(admin["evidence"]) == 14
    assert len({row["url"] for row in admin["evidence"]}) == 14
    again = asyncio.run(service.complete(**kwargs))
    assert len(again["evidence"]) == 5
    assert provider.calls == [5, None, 5]
