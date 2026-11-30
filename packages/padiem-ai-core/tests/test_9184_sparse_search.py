from __future__ import annotations
import asyncio
import pytest
from padiem_ai_core import Evidence
from padiem_ai_core.grounding_runtime import GroundedResearchRuntime
from padiem_ai_core.web_runtime import WebRuntimeError

QUESTION = "오늘 주가지수나 삼전 가격 알 수 있나?"
TITLE = "프리마켓, 삼전 2%·하닉 3% 강세"
STAMP = "2026-11-30T12:40:00+09:00"

def ev(title, url, snippet):
    return Evidence(id=url.rsplit("/",1)[-1], title=title, url=url, snippet=snippet,
                    retrieved_at=STAMP, source_type="search", provider="mock")

FIRST = ev(TITLE, "https://dt.co.kr/article/1", "삼전 프리마켓 강세")
INDEX = ev("코스피 지수 오늘 2510.20", "https://example.com/kospi", "코스피 지수 2510.20")
SAMSUNG = ev("삼성전자 가격 오늘 60500원", "https://example.com/samsung", "삼성전자 가격 60500원")

class Provider:
    def __init__(self, failed=False, first=None):
        self.calls=[]
        self.failed=failed
        self.first=[FIRST] if first is None else first

    async def search(self, query, limit=5):
        self.calls.append(query)
        if len(self.calls)==1: return self.first
        if self.failed: raise WebRuntimeError("web_timeout","timeout",504)
        if "코스피" in query: return [INDEX,FIRST]
        if "삼성전자" in query: return [SAMSUNG]
        return []

    async def fetch(self, url): raise AssertionError("fetch must not run")

def execute(provider, plan='{"queries":["코스피 지수 오늘","삼성전자 가격 오늘"]}'):
    plans=[]
    contexts=[]
    async def planner(question):
        plans.append(question)
        return plan
    async def synthesis(context):
        contexts.append(context)
        return {"answer":"model answer"}
    result=asyncio.run(GroundedResearchRuntime(provider).run_search(
        QUESTION,planner=planner,synthesizer=synthesis,
        additional_system_context=None,max_total_context_chars=None))
    return result,plans,contexts

def test_sparse_headline_triggers_followup_and_passes_numbers_with_source_time():
    p=Provider()
    result, plans, ctx=execute(p)
    assert plans==[QUESTION]
    assert p.calls==[QUESTION,"코스피 지수 오늘","삼성전자 가격 오늘"]
    assert len(ctx)==1
    assert "출처 번호와 함께 정확히 쓰세요" in ctx[0]
    assert "시세의 기준 시각" in ctx[0]
    assert "확인되지 않았다고 밝히고" in ctx[0]
    assert TITLE in ctx[0] and STAMP in ctx[0]
    assert "2510.20" in ctx[0] and "60500" in ctx[0]
    assert [e.url for e in result.prepared.evidence]==[FIRST.url,INDEX.url,SAMSUNG.url]
    assert ctx[0].count(FIRST.url)==1

def test_failed_supplement_does_not_discard_first_source_or_answer():
    p=Provider(failed=True)
    result,plans,ctx=execute(p)
    assert plans==[QUESTION] and len(p.calls)==3
    assert len(ctx)==1 and TITLE in ctx[0]
    assert result.synthesis=={"answer":"model answer"}
    assert [e.url for e in result.prepared.evidence]==[FIRST.url]

def test_bad_planner_falls_back_without_repeating_search():
    p=Provider()
    result,plans,ctx=execute(p,plan="not JSON")
    assert plans==[QUESTION] and p.calls==[QUESTION]
    assert len(ctx)==1
    assert [e.url for e in result.prepared.evidence]==[FIRST.url]

def test_enough_initial_evidence_does_not_plan():
    p=Provider(first=[FIRST,SAMSUNG])
    result,plans,ctx=execute(p)
    assert plans==[] and p.calls==[QUESTION]
    assert len(ctx)==1 and len(result.prepared.evidence)==2


def test_empty_initial_evidence_can_be_recovered_by_planned_followup():
    from padiem_ai_core import Evidence

    class EmptyThenRelevant:
        def __init__(self):
            self.calls = []

        async def search(self, query, limit=5):
            self.calls.append((query, limit))
            if len(self.calls) == 1:
                return []
            return [Evidence(
                id="recovered", title="samsung stock price index recovered",
                url="https://example.com/recovered",
                snippet="samsung stock price index evidence recovered",
                retrieved_at="2026-11-30T12:40:00+09:00",
                provider="mock", source_type="search",
            )]

        async def fetch(self, url):
            raise AssertionError("Fetch is not part of simple search")

    import asyncio
    provider = EmptyThenRelevant()
    contexts = []

    async def planner(_):
        return '{"queries":["samsung stock price index"]}'

    async def synthesis(context):
        contexts.append(context)
        return {"answer": "recovered"}

    result = asyncio.run(GroundedResearchRuntime(provider).run_search(
        "samsung stock price",
        planner=planner,
        synthesizer=synthesis,
        additional_system_context=None,
        max_total_context_chars=None,
    ))
    assert provider.calls == [
        ("samsung stock price", 5),
        ("samsung stock price index", 5),
    ]
    assert result.synthesis["answer"] == "recovered"
    assert len(result.prepared.evidence) == 1
    assert "recovered" in contexts[0]
