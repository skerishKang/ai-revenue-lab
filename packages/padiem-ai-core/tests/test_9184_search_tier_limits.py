"""#9184 C: verified administrator has no local web evidence ceiling."""
from __future__ import annotations

import asyncio

import pytest

from padiem_ai_core import Evidence
from padiem_ai_core.grounding_runtime import (
    GroundingPolicy, GroundedResearchRuntime, parse_research_queries,
    dedupe_evidence,
)
from padiem_ai_core.tier_limits import ADMIN_LIMITS, MEMBER_LIMITS
from padiem_ai_core.web_runtime import MockWebProvider, web_search_tier_context


def run(coro):
    return asyncio.run(coro)


def item(i, *, large=False):
    return Evidence(
        id=f"ev{i}", title=f"삼성전자 주가 자료 {i}",
        url=f"https://example.com/stock/{i}",
        snippet=f"삼성전자 주가 근거 {i} " + ("A" * 3000 if large else "근거"),
        retrieved_at="2026-11-30T12:40:00+09:00",
        source_type="search", provider="mock",
    )


class ManyResultsProvider:
    def __init__(self):
        self.calls = []

    async def search(self, query, limit=5):
        self.calls.append((query, limit))
        found = [item(i, large=True) for i in range(44)]
        return found if limit is None else found[:limit]

    async def fetch(self, url):
        raise AssertionError("No full-page fetch needed")


def test_verified_admin_policy_is_unbounded_and_member_defaults_unchanged():
    member = GroundingPolicy()
    admin = GroundingPolicy.for_tier_limits(ADMIN_LIMITS)
    unknown = GroundingPolicy.for_tier_limits(object())
    assert member == unknown
    assert member.max_simple_sources == MEMBER_LIMITS.grounded_sources == 5
    assert member.max_research_queries == MEMBER_LIMITS.research_queries == 3
    assert member.max_research_sources == MEMBER_LIMITS.research_sources == 10
    assert member.max_page_fetches == MEMBER_LIMITS.research_page_fetches == 3
    assert member.search_limit_per_query == MEMBER_LIMITS.web_search_results == 5
    assert member.max_evidence_snippet_chars == MEMBER_LIMITS.evidence_snippet_chars == 2000
    for attr in ("max_simple_sources","max_research_queries","max_research_sources",
                 "max_page_fetches","search_limit_per_query","max_evidence_snippet_chars"):
        assert getattr(admin, attr) is None
    assert admin.source_quality_policy.max_candidates is None
    assert admin.source_quality_policy.max_selected_sources is None


def test_member_still_rejects_bigger_search_and_admin_context_resets():
    provider = MockWebProvider()
    with pytest.raises(ValueError, match="between 1 and 5"):
        run(provider.search("삼성전자", limit=12))
    with web_search_tier_context(ADMIN_LIMITS):
        results = run(provider.search("삼성전자", limit=12))
        assert len(results) == 12
    with pytest.raises(ValueError, match="between 1 and 5"):
        run(provider.search("삼성전자", limit=12))
    # A constructed but unrecognized policy row cannot grant admin capacity.
    with web_search_tier_context(object()):
        with pytest.raises(ValueError):
            run(provider.search("삼성전자", limit=12))


def test_member_grounding_uses_five_sources_admin_uses_all_fourteen_and_long_snippets():
    provider = ManyResultsProvider()
    async def synthesize(context):
        return context
    member = run(GroundedResearchRuntime(provider).run_search(
        "삼성전자 주가", synthesizer=synthesize,
        additional_system_context=None, max_total_context_chars=None,
    ))
    assert len(member.prepared.evidence) == 5
    assert len(member.prepared.evidence[0].snippet) > 2000
    assert provider.calls == [("삼성전자 주가", 5)]
    admin_runtime = GroundedResearchRuntime(
        provider, policy=GroundingPolicy.for_tier_limits(ADMIN_LIMITS),
    )
    with web_search_tier_context(ADMIN_LIMITS):
        admin = run(admin_runtime.run_search(
            "삼성전자 주가", synthesizer=synthesize,
            additional_system_context=None, max_total_context_chars=None,
        ))
    assert provider.calls[-1] == ("삼성전자 주가", None)
    assert len(admin.prepared.evidence) == 44
    assert len(admin.synthesis) > len(member.synthesis)
    assert "A" * 3000 in admin.prepared.context
    assert "A" * 3000 not in member.prepared.context


def test_admin_planner_and_dedupe_allow_more_than_member_counts():
    answer='{"queries":[' + ",".join(f'"삼성전자 주가 {i}"' for i in range(9)) + "]}"
    admin_policy=GroundingPolicy.for_tier_limits(ADMIN_LIMITS)
    queries, fallback=parse_research_queries(answer, "삼성전자 주가", policy=admin_policy)
    assert len(queries)==9 and fallback is False
    member_queries, member_fallback=parse_research_queries(answer,"삼성전자 주가")
    assert member_queries==("삼성전자 주가",) and member_fallback is True
    sources=[item(i) for i in range(14)]
    assert len(dedupe_evidence(sources,limit=10))==10
    assert len(dedupe_evidence(sources,limit=None,max_allowed=None))==14
    with pytest.raises(ValueError):
        dedupe_evidence(sources,limit=None)


def test_verified_admin_deep_research_has_no_query_source_or_fetch_count_ceiling():
    import json

    class FetchingProvider(ManyResultsProvider):
        def __init__(self):
            super().__init__()
            self.fetches = []

        async def fetch(self, url):
            self.fetches.append(url)
            return item(int(url.rsplit("/", 1)[-1]))

    provider = FetchingProvider()
    runtime = GroundedResearchRuntime(
        provider, policy=GroundingPolicy.for_tier_limits(ADMIN_LIMITS),
    )

    async def plan(_):
        return json.dumps({"queries": [f"삼성전자 주가 {i}" for i in range(4)]})

    async def synthesize(context):
        return {"text_length": len(context)}

    with web_search_tier_context(ADMIN_LIMITS):
        result = run(runtime.run_deep_research(
            "삼성전자 주가", planner=plan, synthesizer=synthesize,
            additional_system_context=None, max_total_context_chars=None,
        ))
    assert len(provider.calls) == 4
    assert all(limit is None for _, limit in provider.calls)
    assert len(result.prepared.evidence) == 44
    assert len(provider.fetches) == 44
    assert result.progress.queries_planned == 4
    assert result.progress.pages_enriched == 44


def test_upstream_daum_page_limit_remains_even_for_admin():
    from padiem_ai_core.web_runtime import _limit
    with web_search_tier_context(ADMIN_LIMITS):
        assert _limit(None, provider_max=50) == 50
        assert _limit(50, provider_max=50) == 50
        with pytest.raises(ValueError, match="provider bound"):
            _limit(51, provider_max=50)
    with pytest.raises(ValueError, match="between 1 and 5"):
        _limit(6, provider_max=50)


def test_daum_provider_respects_upstream_fifty_and_preserves_admin_preview():
    import httpx
    from padiem_ai_core.web_runtime import DaumWebProvider, WebRuntimeConfig

    params = []
    async def handler(request):
        params.append(dict(request.url.params))
        return httpx.Response(200, json={"documents": [{
            "title": "삼성전자 주가",
            "contents": "삼성전자 " + ("A" * 3100),
            "url": "https://example.com/market",
        }]})
    provider = DaumWebProvider(
        WebRuntimeConfig(provider="daum", daum_rest_api_key="test-only"),
        httpx.MockTransport(handler),
    )
    member = run(provider.search("삼성전자", limit=5))
    assert params[-1]["size"] == "5"
    assert len(member[0].snippet) <= 2001

    with web_search_tier_context(ADMIN_LIMITS):
        admin = run(provider.search("삼성전자", limit=None))
    assert params[-1]["size"] == "50"
    assert len(admin) == 1
    assert "A" * 3100 in admin[0].snippet
