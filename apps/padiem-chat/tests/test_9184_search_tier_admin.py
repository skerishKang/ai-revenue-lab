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
    assert service._request_search_runtime()[2].max_tokens == 300
    with request_tier_context("admin"):
        runtime, limits, planner = service._request_search_runtime()
        assert limits is ADMIN_LIMITS
        assert runtime._policy.max_simple_sources is None
        assert runtime._policy.max_research_queries is None
        assert runtime._policy.max_research_sources is None
        assert runtime._policy.max_page_fetches is None
        assert runtime._policy.max_evidence_snippet_chars is None
        assert "3개 이하" not in planner.system_instruction
        assert planner.max_tokens is None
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


def test_sparse_search_planner_uses_admin_unbounded_queries_sources_and_member_defaults():
    """One sparse first hit; the planner follows member limits but not admin limits."""
    from app.task_modes import get_task_mode
    from app.tool_presentations import get_tool_presentation
    from padiem_ai_core import Evidence

    question = "samsung stock price market index"

    class Provider:
        def __init__(self):
            self.calls = []

        async def search(self, query, limit=5):
            self.calls.append((query, limit))
            if query == question:
                return [self.hit("initial")]
            sequence = int(query.rsplit(" ", 1)[-1])
            return [self.hit(f"{sequence}-{i}") for i in range(4)]

        @staticmethod
        def hit(suffix):
            return Evidence(
                id=f"hit-{suffix}",
                title=f"samsung stock price index {suffix}",
                url=f"https://example.com/stocks/{suffix}",
                snippet=f"samsung stock price index evidence {suffix}",
                retrieved_at="2026-11-30T12:40:00+09:00",
                source_type="search", provider="mock",
            )

        async def fetch(self, url):
            raise AssertionError("fetch must not run")

    class Client:
        def __init__(self):
            self.planner_skills = []
            self.synthesized = []

        async def complete(self, messages, *, skill, additional_system_context=None):
            if skill.id == "research_planner":
                self.planner_skills.append(skill)
                count = 8 if "3개 이하" not in skill.system_instruction else 3
                return {"answer": '{"queries":[' + ",".join(
                    f'"samsung stock price index {i}"' for i in range(count)
                ) + "]}"}
            self.synthesized.append(additional_system_context)
            return {"answer": "grounded"}

    provider, client = Provider(), Client()
    service = GroundedChatService(client, provider)
    kwargs = dict(
        messages=[{"role": "user", "content": question}],
        skill=get_task_mode("plan"),
        tool=get_tool_presentation("web_search"),
        tool_input=question,
    )
    member = asyncio.run(service.complete(**kwargs))
    member_calls = list(provider.calls)
    assert [limit for _, limit in member_calls] == [5, 5]
    assert len(member["evidence"]) == 5
    assert len(client.planner_skills) == 1
    assert "3개 이하" in client.planner_skills[0].system_instruction

    provider.calls.clear()
    with request_tier_context("admin"):
        admin = asyncio.run(service.complete(**kwargs))
    assert len(client.planner_skills) == 2
    assert "3개 이하" not in client.planner_skills[1].system_instruction
    assert len(provider.calls) == 9  # initial plus eight planned queries
    assert all(limit is None for _, limit in provider.calls)
    assert len(admin["evidence"]) == 33  # 1 + 8*4 unique sources (> 10)
    assert len({source["url"] for source in admin["evidence"]}) == 33
    assert len(client.synthesized) == 2
    assert "samsung stock price index evidence 7-3" in client.synthesized[-1]

    provider.calls.clear()
    again = asyncio.run(service.complete(**kwargs))
    assert len(again["evidence"]) == 5
    assert all(limit == 5 for _, limit in provider.calls)
