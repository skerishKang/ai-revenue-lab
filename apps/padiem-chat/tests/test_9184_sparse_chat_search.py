"""Mocked Chat-to-Core sparse web-search wiring, without external providers."""
from __future__ import annotations
import asyncio

from app.chat_search_dates import dated_search_query
from app.grounding import GroundedChatService
from app.task_modes import get_task_mode
from app.tool_presentations import ToolPresentationDescriptor
from app.web_tools import WebToolError
from padiem_ai_core import Evidence

QUESTION = "오늘 주가지수나 삼전 가격 알 수 있나?"

def evidence(title, url, snippet):
    return Evidence(
        id=url.rsplit("/", 1)[-1], title=title, url=url, snippet=snippet,
        retrieved_at="2026-11-30T12:40:00+09:00",
        provider="mock", source_type="search",
    )

class Provider:
    def __init__(self, fail=False):
        self.calls=[]
        self.fail=fail

    async def search(self, query, limit=5):
        self.calls.append(query)
        if len(self.calls)==1:
            return [evidence("프리마켓 삼전 2% 하닉 3% 강세",
                             "https://dt.co.kr/1", "삼전 2% 상승")]
        if self.fail:
            raise WebToolError("web_timeout", "timeout", 504)
        return [evidence("코스피 지수 2500.00", "https://example.com/kospi",
                         "코스피 지수 2500.00")]

    async def fetch(self, url):
        raise AssertionError("web_fetch not used")

class Client:
    def __init__(self):
        self.calls=[]

    async def complete(self, messages, *, skill, additional_system_context=None):
        self.calls.append((skill.id, additional_system_context))
        if skill.id == "research_planner":
            return {"answer": '{"queries":["코스피 지수 오늘"]}'}
        return {"answer": "삼전 프리마켓 2% 상승 [1]. 코스피 2500.00 [2]."}

def execute(fail=False):
    provider=Provider(fail)
    model=Client()
    tool=ToolPresentationDescriptor(id="web_search",title="웹 검색",description="근거 검색")
    result=asyncio.run(GroundedChatService(model,provider).complete(
        [{"role":"user","content":QUESTION}],
        skill=get_task_mode("plan"),
        tool=tool,
        tool_input=None,
    ))
    return provider,model,result

def test_chat_calls_existing_planner_and_shares_both_sources_in_system_context():
    provider,model,reply=execute()
    assert provider.calls==[dated_search_query(QUESTION)[0],"코스피 지수 오늘"]
    assert [name for name,_ in model.calls]==["research_planner","plan"]
    assert reply["answer_status"]=="answered_with_evidence"
    assert len(reply["evidence"])==2
    context=model.calls[-1][1]
    assert "삼전 2%" in context and "2500.00" in context
    assert "출처 번호와 함께 정확히 쓰세요" in context

def test_chat_supplement_failure_keeps_source_and_returns_answer():
    provider,model,reply=execute(fail=True)
    assert provider.calls==[dated_search_query(QUESTION)[0],"코스피 지수 오늘"]
    assert [name for name,_ in model.calls]==["research_planner","plan"]
    assert reply["answer_status"]=="answered_with_evidence"
    assert len(reply["evidence"])==1
    assert "삼전 2%" in model.calls[-1][1]
