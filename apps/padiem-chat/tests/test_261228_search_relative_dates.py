"""Relative date words become KST dates in search queries and model guidance."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from app.auto_grounding import AutoGroundingService
from app.chat_search_dates import dated_search_query, search_date_note
from app.evidence import Evidence
from app.grounding import GroundedChatService
from app.task_modes import get_task_mode
from app.tool_presentations import get_tool_presentation
from padiem_ai_core.dispatch_preinstruction import ASIA_SEOUL

KST = timezone(timedelta(hours=9))
WEATHER = "광주 내일 날씨 알려 줘"


class Provider:
    def __init__(self, *, page_snippet="2026-12-29 광주 예보: 맑음"):
        self.search_queries = []
        self.fetch_urls = []
        self.page_snippet = page_snippet

    async def search(self, query, limit=5):
        self.search_queries.append(query)
        return [
            Evidence(id="ev_1", title="광주 날씨", url="https://example.com/weather/1",
                     snippet="짧은 검색 결과", provider="test", retrieved_at="2026-12-28T00:00:00Z",
                     source_type="search"),
            Evidence(id="ev_2", title="광주 예보", url="https://example.com/weather/2",
                     snippet="짧은 검색 결과 2", provider="test", retrieved_at="2026-12-28T00:00:00Z",
                     source_type="search"),
        ]

    async def fetch(self, url):
        self.fetch_urls.append(url)
        return Evidence(id="fetch_" + url.rsplit("/", 1)[-1], title="예보 본문", url=url,
                        snippet=self.page_snippet, provider="test", retrieved_at="2026-12-28T00:00:00Z",
                        source_type="fetch")


class Model:
    def __init__(self):
        self.contexts = []

    async def complete(self, messages, **kwargs):
        self.contexts.append(kwargs.get("additional_system_context") or "")
        return {"answer": "answered"}


def test_relative_dates_follow_kst_across_midnight() -> None:
    late = datetime(2026, 12, 27, 23, 50, tzinfo=KST)
    early = datetime(2026, 12, 28, 0, 10, tzinfo=KST)
    assert dated_search_query(WEATHER, now=late) == (WEATHER + " 2026-12-28", ("2026-12-28",))
    assert dated_search_query(WEATHER, now=early) == (WEATHER + " 2026-12-29", ("2026-12-29",))
    utc_late = datetime(2026, 12, 27, 14, 50, tzinfo=timezone.utc)
    assert dated_search_query(WEATHER, now=utc_late) == (WEATHER + " 2026-12-28", ("2026-12-28",))


def test_relative_dates_at_month_end_and_year_end() -> None:
    assert dated_search_query(WEATHER, now=datetime(2027, 1, 31, 23, 50, tzinfo=KST))[0].endswith("2027-02-01")
    assert dated_search_query(WEATHER, now=datetime(2026, 12, 31, 23, 50, tzinfo=KST))[0].endswith("2027-01-01")
    late_2028 = datetime(2028, 2, 28, 23, 50, tzinfo=KST)
    assert dated_search_query(WEATHER, now=late_2028)[0].endswith("2028-02-29")


def test_today_tomorrow_and_weekend_words_keep_the_original_text() -> None:
    thursday = datetime(2026, 12, 24, 14, 0, tzinfo=KST)
    for question, label in [
        ("오늘 서울 날씨", "2026-12-24"),
        ("모레 부산 날씨", "2026-12-26"),
        ("이번 주말 서울 날씨 어때?", "2026-12-26~2026-12-27"),
    ]:
        query, labels = dated_search_query(question, now=thursday)
        assert query.startswith(question + " ")
        assert query.endswith(label)
        assert labels == (label,)


def test_question_without_date_words_keeps_exact_query() -> None:
    question = "서울에서 부산 가는 KTX 표값 얼마야?"
    assert dated_search_query(question, now=datetime(2026, 12, 27, 12, 0, tzinfo=KST)) == (question, ())


def test_weather_search_appends_date_fetches_body_and_adds_date_note() -> None:
    provider = Provider()
    clock = lambda: datetime(2026, 12, 28, 23, 50, tzinfo=KST)
    service = AutoGroundingService(provider, clock=clock)
    plan = asyncio.run(service.prepare(
        [{"role": "user", "content": WEATHER}], skill=get_task_mode(),
        additional_system_context="BASE",
    ))
    assert provider.search_queries == [WEATHER + " 2026-12-29"]
    assert provider.fetch_urls == ["https://example.com/weather/1", "https://example.com/weather/2"]
    assert plan.prepared is not None
    context = plan.prepared.context
    assert context.startswith("BASE\n\n")
    assert "2026-12-29 광주 예보: 맑음" in context
    assert search_date_note(("2026-12-29",)) in context
    assert "예보 날짜(2026-12-29)" in context
    assert "출처를 밝히세요" in context
    assert "지어내지 말고" in context and "예보가 없다고 말하세요" in context


def test_missing_date_in_evidence_still_reaches_model_with_no_invention_note() -> None:
    provider = Provider(page_snippet="오늘의 짧은 날씨 소식만 있습니다.")
    clock = lambda: datetime(2026, 12, 28, 23, 50, tzinfo=KST)
    plan = asyncio.run(AutoGroundingService(provider, clock=clock).prepare(
        [{"role": "user", "content": WEATHER}], skill=get_task_mode(),
        additional_system_context=None,
    ))
    context = plan.prepared.context
    assert "오늘의 짧은 날씨 소식만 있습니다." in context
    assert "검색 근거에 2026-12-29의 예보가 없으면" in context
    assert "근거에 그 날짜의 예보가 없다고 말하세요" in context


def test_non_search_greeting_draft_does_not_search_weather_or_add_note() -> None:
    provider = Provider()
    clock = lambda: datetime(2026, 12, 28, 23, 50, tzinfo=KST)
    plan = asyncio.run(AutoGroundingService(provider, clock=clock).prepare(
        [{"role": "user", "content": "내일 회의에서 할 인사말 써 줘"}],
        skill=get_task_mode(), additional_system_context=None,
    ))
    assert plan.searched is False
    assert provider.search_queries == [] and provider.fetch_urls == []
    assert plan.date_note is None


def test_completed_grounded_web_search_uses_same_dated_query_and_note() -> None:
    provider = Provider()
    model = Model()
    clock = lambda: datetime(2026, 12, 28, 23, 50, tzinfo=KST)
    service = GroundedChatService(model, provider, clock=clock)
    result = asyncio.run(service.complete(
        [{"role": "user", "content": WEATHER}], skill=get_task_mode(),
        tool=get_tool_presentation("web_search"), tool_input=None,
        additional_system_context="BASE",
    ))
    assert result["answer"] == "answered"
    assert provider.search_queries == [WEATHER + " 2026-12-29"]
    assert len(provider.fetch_urls) == 2
    assert model.contexts and search_date_note(("2026-12-29",)) in model.contexts[-1]


def test_date_text_uses_existing_kst_constant() -> None:
    late = datetime(2026, 12, 27, 23, 50, tzinfo=ASIA_SEOUL)
    assert dated_search_query(WEATHER, now=late)[1] == ("2026-12-28",)
