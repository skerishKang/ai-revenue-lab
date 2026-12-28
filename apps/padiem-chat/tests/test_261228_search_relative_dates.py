"""Relative date words become KST dates in model guidance without changing search queries."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from app.auto_grounding import AutoGroundingService
from app.chat_search_dates import resolved_search_dates, search_date_note
from app.evidence import Evidence
from app.grounding import GroundedChatService
from app.task_modes import get_task_mode
from app.tool_presentations import get_tool_presentation
from padiem_ai_core.dispatch_preinstruction import ASIA_SEOUL

KST = timezone(timedelta(hours=9))
WEATHER = "광주 내일 날씨 알려 줘"


class Provider:
    def __init__(self, *, snippet="짧은 검색 결과"):
        self.search_queries = []
        self.fetch_urls = []
        self.snippet = snippet

    async def search(self, query, limit=5):
        self.search_queries.append(query)
        return [
            Evidence(id="ev_1", title="광주 날씨", url="https://example.com/weather/1",
                     snippet=self.snippet, provider="test", retrieved_at="2026-12-28T00:00:00Z",
                     source_type="search"),
            Evidence(id="ev_2", title="광주 예보", url="https://example.com/weather/2",
                     snippet="짧은 검색 결과 2", provider="test", retrieved_at="2026-12-28T00:00:00Z",
                     source_type="search"),
        ]

    async def fetch(self, url):
        self.fetch_urls.append(url)
        raise AssertionError("automatic search must not fetch page bodies")


class Model:
    def __init__(self):
        self.contexts = []

    async def complete(self, messages, **kwargs):
        self.contexts.append(kwargs.get("additional_system_context") or "")
        return {"answer": "answered"}


def test_relative_dates_follow_kst_across_midnight() -> None:
    late = datetime(2026, 12, 27, 23, 50, tzinfo=KST)
    early = datetime(2026, 12, 28, 0, 10, tzinfo=KST)
    assert resolved_search_dates(WEATHER, now=late) == ("2026-12-28",)
    assert resolved_search_dates(WEATHER, now=early) == ("2026-12-29",)
    utc_late = datetime(2026, 12, 27, 14, 50, tzinfo=timezone.utc)
    assert resolved_search_dates(WEATHER, now=utc_late) == ("2026-12-28",)


def test_relative_dates_at_month_end_and_year_end() -> None:
    assert resolved_search_dates(WEATHER, now=datetime(2027, 1, 31, 23, 50, tzinfo=KST)) == ("2027-02-01",)
    assert resolved_search_dates(WEATHER, now=datetime(2026, 12, 31, 23, 50, tzinfo=KST)) == ("2027-01-01",)
    late_2028 = datetime(2028, 2, 28, 23, 50, tzinfo=KST)
    assert resolved_search_dates(WEATHER, now=late_2028) == ("2028-02-29",)


def test_today_tomorrow_and_weekend_words_resolve_to_labels() -> None:
    thursday = datetime(2026, 12, 24, 14, 0, tzinfo=KST)
    for question, label in [
        ("오늘 서울 날씨", "2026-12-24"),
        ("모레 부산 날씨", "2026-12-26"),
        ("이번 주말 서울 날씨 어때?", "2026-12-26~2026-12-27"),
    ]:
        assert resolved_search_dates(question, now=thursday) == (label,)


def test_question_without_date_words_returns_no_labels() -> None:
    question = "서울에서 부산 가는 KTX 표값 얼마야?"
    assert resolved_search_dates(question, now=datetime(2026, 12, 27, 12, 0, tzinfo=KST)) == ()


def test_auto_search_keeps_original_question_and_adds_date_note() -> None:
    provider = Provider()
    clock = lambda: datetime(2026, 12, 28, 23, 50, tzinfo=KST)
    service = AutoGroundingService(provider, clock=clock)
    plan = asyncio.run(service.prepare(
        [{"role": "user", "content": WEATHER}], skill=get_task_mode(),
        additional_system_context="BASE",
    ))
    assert provider.search_queries == [WEATHER]
    assert provider.fetch_urls == []
    assert plan.prepared is not None
    context = plan.prepared.context
    assert context.startswith("BASE\n\n")
    assert "짧은 검색 결과" in context
    assert search_date_note(("2026-12-29",)) in context
    assert "질문이 가리키는 날짜는 한국 시간 기준 2026-12-29입니다" in context
    assert "다른 날짜의 내용을 이 날짜의 것처럼 말하지 마세요" in context
    assert "찾지 못했다고 말하고" in context and "가장 가까운 내용" in context


def test_missing_date_in_evidence_still_reaches_model_with_no_invention_note() -> None:
    provider = Provider(snippet="오늘의 짧은 날씨 소식만 있습니다.")
    clock = lambda: datetime(2026, 12, 28, 23, 50, tzinfo=KST)
    plan = asyncio.run(AutoGroundingService(provider, clock=clock).prepare(
        [{"role": "user", "content": WEATHER}], skill=get_task_mode(),
        additional_system_context=None,
    ))
    assert provider.search_queries == [WEATHER]
    context = plan.prepared.context
    assert "오늘의 짧은 날씨 소식만 있습니다." in context
    assert "이 날짜의 내용이 근거에 없으면" in context
    assert "찾지 못했다고 말하고" in context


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


def test_completed_grounded_web_search_keeps_query_and_adds_note() -> None:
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
    assert provider.search_queries == [WEATHER]
    assert provider.fetch_urls == []
    assert model.contexts and search_date_note(("2026-12-29",)) in model.contexts[-1]


def test_date_text_uses_existing_kst_constant() -> None:
    late = datetime(2026, 12, 27, 23, 50, tzinfo=ASIA_SEOUL)
    assert resolved_search_dates(WEATHER, now=late) == ("2026-12-28",)


def test_rate_and_news_date_note_has_no_weather_words() -> None:
    noon = datetime(2026, 12, 28, 12, 0, tzinfo=KST)
    for question in ("오늘 환율 얼마야?", "오늘 뉴스 알려 줘"):
        labels = resolved_search_dates(question, now=noon)
        assert labels == ("2026-12-28",)
        note = search_date_note(labels)
        assert note is not None and "2026-12-28" in note
        assert "예보" not in note and "날씨" not in note
        assert "이 날짜의 내용이 근거에 없으면" in note
