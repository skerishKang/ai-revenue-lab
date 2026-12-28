"""KMA short-term forecast grounding and fallback behavior (fake HTTP responses only)."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from datetime import datetime, timedelta, timezone

import httpx as real_httpx
import pytest

from app.auto_grounding import AutoGroundingService
from app.evidence import Evidence
from app.grounding import GroundedChatService
from app.public_chat import public_evidence
from app.task_modes import get_task_mode
from app.tool_presentations import get_tool_presentation

KST = timezone(timedelta(hours=9))
KEY = "SECRET-KMA-TEST-KEY-42"
SOURCE_URL = "https://www.data.go.kr/data/15084084/openapi.do"


def _wf():
    import app.weather_forecast as module
    return module


@pytest.fixture(autouse=True)
def _clear_cache():
    with contextlib.suppress(Exception):
        _wf().clear_weather_cache()
    yield
    with contextlib.suppress(Exception):
        _wf().clear_weather_cache()


class SearchProvider:
    def __init__(self):
        self.search_queries = []
        self.fetch_urls = []

    async def search(self, query, limit=5):
        self.search_queries.append(query)
        return [Evidence(
            id="ev_search", title=query[:40] or "검색",
            url="https://example.com/search", snippet=f"{query} 검색 결과 요약입니다.",
            provider="test", retrieved_at="2026-12-28T00:00:00Z",
            source_type="search",
        )]

    async def fetch(self, url):
        self.fetch_urls.append(url)
        raise AssertionError("weather forecast must not fetch search pages")


class Model:
    def __init__(self):
        self.contexts = []

    async def complete(self, messages, **kwargs):
        self.contexts.append(kwargs.get("additional_system_context") or "")
        return {"answer": "answered"}


def _item(nx, ny, date, time, category, value):
    return {
        "baseDate": "20261228", "baseTime": "1100", "nx": nx, "ny": ny,
        "category": category, "fcstDate": date, "fcstTime": time,
        "fcstValue": str(value),
    }


def _items(nx, ny, dates=("20261228", "20261229", "20261230", "20261231"), *, missing=False):
    items = []
    for idx, day in enumerate(dates):
        tmn = "-999" if missing else -3 + idx
        tmx = "-999" if missing else 4 + idx
        items.extend([
            _item(nx, ny, day, "0600", "TMN", tmn),
            _item(nx, ny, day, "1500", "TMX", tmx),
            _item(nx, ny, day, "0900", "SKY", "-999" if missing else 1),
            _item(nx, ny, day, "0900", "PTY", "-999" if missing else 0),
            _item(nx, ny, day, "0900", "POP", "-999" if missing else 20),
            _item(nx, ny, day, "1500", "SKY", "-999" if missing else 3),
            _item(nx, ny, day, "1500", "PTY", "-999" if missing else 1),
            _item(nx, ny, day, "1500", "POP", "-999" if missing else 60),
        ])
    return items


def _payload(items):
    return {"response": {
        "header": {"resultCode": "00", "resultMsg": "NORMAL_SERVICE"},
        "body": {"items": {"item": items}, "totalCount": len(items)},
    }}


def _install_http(monkeypatch, handler):
    module = _wf()
    real_client = real_httpx.AsyncClient
    requests = []

    async def wrapped(request):
        requests.append(request)
        return await handler(request)

    def factory(*args, **kwargs):
        kwargs["transport"] = real_httpx.MockTransport(wrapped)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(module.httpx, "AsyncClient", factory)
    return requests


async def _ok_handler(request):
    params = request.url.params
    return real_httpx.Response(200, json=_payload(
        _items(params["nx"], params["ny"])
    ))


async def _prepare(question, *, now, provider=None, **kwargs):
    module = _wf()
    return await module.prepare_weather_grounding(
        question,
        additional_system_context="BASE",
        max_total_context_chars=14_000,
        now=now,
        **kwargs,
    )


def _service(provider, now):
    return AutoGroundingService(provider, clock=lambda: now)


def _auto(service, question, **kwargs):
    return asyncio.run(service.prepare(
        [{"role": "user", "content": question}], skill=get_task_mode(),
        additional_system_context="BASE", **kwargs,
    ))


def test_region_lookup_examples_alias_and_ambiguous_names() -> None:
    module = _wf()
    gwangju = module.resolve_region("광주 내일 날씨 알려 줘")
    assert gwangju is not None and (gwangju.x, gwangju.y) == (51, 67)
    assert "광주" in gwangju.label and "전남광주통합특별시" in gwangju.label
    seoul = module.resolve_region("서울 오늘 날씨 알려 줘")
    assert seoul is not None and (seoul.x, seoul.y) == (60, 127)
    suwon = module.resolve_region("수원 영통구 모레 날씨 어때?")
    assert suwon is not None and (suwon.x, suwon.y) == (61, 120)
    assert "수원시영통구" in suwon.label
    assert module.resolve_region("중구 날씨 알려 줘") is None
    assert module.resolve_region("내일 날씨 알려 줘") is None


def test_forecast_base_rounds_at_publication_and_calendar_boundaries() -> None:
    module = _wf()
    cases = [
        (datetime(2026, 12, 28, 4, 59, tzinfo=KST), "20261228", "0200"),
        (datetime(2026, 12, 28, 5, 5, tzinfo=KST), "20261228", "0200"),
        (datetime(2026, 12, 28, 5, 10, tzinfo=KST), "20261228", "0500"),
        (datetime(2026, 12, 28, 0, 5, tzinfo=KST), "20261227", "2300"),
        (datetime(2026, 12, 28, 23, 59, tzinfo=KST), "20261228", "2300"),
        (datetime(2027, 1, 1, 1, 0, tzinfo=KST), "20261231", "2300"),
    ]
    for now, date, time in cases:
        assert module.latest_forecast_base(now) == (date, time)


def test_guangju_tomorrow_evidence_uses_only_target_date(monkeypatch) -> None:
    monkeypatch.setenv("PADIEM_CHAT_KMA_SERVICE_KEY", KEY)
    requests = _install_http(monkeypatch, _ok_handler)
    now = datetime(2026, 12, 28, 12, 0, tzinfo=KST)
    prepared = asyncio.run(_prepare("광주 내일 날씨 알려 줘", now=now))
    assert prepared is not None and len(prepared.evidence) == 1
    context = prepared.context
    assert "광주" in context and "전남광주통합특별시" in context
    assert "2026-12-29 (화)" in context
    assert "최저 기온: -2℃" in context
    assert "최고 기온: 5℃" in context
    assert "하늘: 맑음" in context and "비나 눈: 없음" in context and "강수확률: 20%" in context
    assert "발표 시각: 2026-12-28 11:00" in context and "1100" in context
    assert "기상청 단기예보" in context and SOURCE_URL in context
    assert "2026-12-30" not in context
    assert len(requests) == 1
    request = requests[0]
    assert request.url.host == "apis.data.go.kr"
    assert request.url.path.endswith("/VilageFcstInfoService_2.0/getVilageFcst")
    assert request.url.params["base_date"] == "20261228"
    assert request.url.params["base_time"] == "1100"
    assert request.url.params["nx"] == "51" and request.url.params["ny"] == "67"


def test_seoul_today_suwon_yeongtong_more_and_missing_date(monkeypatch) -> None:
    monkeypatch.setenv("PADIEM_CHAT_KMA_SERVICE_KEY", KEY)
    _install_http(monkeypatch, _ok_handler)
    now = datetime(2026, 12, 28, 12, 0, tzinfo=KST)
    for question, date, region in [
        ("서울 오늘 날씨 알려 줘", "2026-12-28 (월)", "서울특별시"),
        ("수원 영통구 모레 날씨 어때?", "2026-12-30 (수)", "수원시영통구"),
        ("서울 날씨 알려 줘", "2026-12-28 (월)", "서울특별시"),
    ]:
        prepared = asyncio.run(_prepare(question, now=now))
        assert prepared is not None
        assert date in prepared.context and region in prepared.context

    beyond = asyncio.run(_prepare("서울 4일 뒤 날씨 알려 줘", now=now))
    assert beyond is None


def test_missing_values_are_not_temperature_numbers(monkeypatch) -> None:
    monkeypatch.setenv("PADIEM_CHAT_KMA_SERVICE_KEY", KEY)

    async def handler(request):
        params = request.url.params
        items = [
            _item(params["nx"], params["ny"], "20261228", "0600", "TMN", "2"),
            _item(params["nx"], params["ny"], "20261228", "1500", "TMX", "-999"),
            _item(params["nx"], params["ny"], "20261228", "0900", "SKY", "-999"),
            _item(params["nx"], params["ny"], "20261228", "0900", "PTY", ""),
            _item(params["nx"], params["ny"], "20261228", "0900", "POP", "-999"),
        ]
        return real_httpx.Response(200, json=_payload(items))

    _install_http(monkeypatch, handler)
    now = datetime(2026, 12, 28, 12, 0, tzinfo=KST)
    prepared = asyncio.run(_prepare("서울 오늘 날씨 알려 줘", now=now))
    assert prepared is not None
    context = prepared.context
    assert "-999" not in context
    assert "최고 기온: 없음" in context
    assert "하늘: 없음" in context and "강수확률: 없음" in context


def test_same_region_and_announcement_reuses_memory_cache(monkeypatch) -> None:
    monkeypatch.setenv("PADIEM_CHAT_KMA_SERVICE_KEY", KEY)
    requests = _install_http(monkeypatch, _ok_handler)
    now = datetime(2026, 12, 28, 12, 0, tzinfo=KST)
    first = asyncio.run(_prepare("서울 오늘 날씨 알려 줘", now=now))
    second = asyncio.run(_prepare("서울 내일 날씨 알려 줘", now=now))
    assert first is not None and second is not None
    assert len(requests) == 1


def test_date_not_in_response_falls_back(monkeypatch) -> None:
    monkeypatch.setenv("PADIEM_CHAT_KMA_SERVICE_KEY", KEY)

    async def short_handler(request):
        params = request.url.params
        return real_httpx.Response(200, json=_payload(_items(
            params["nx"], params["ny"],
            dates=("20261228", "20261229", "20261230"),
        )))

    _install_http(monkeypatch, short_handler)
    now = datetime(2026, 12, 28, 12, 0, tzinfo=KST)
    assert asyncio.run(_prepare("서울 글피 뒤 날씨 알려 줘", now=now)) is None
    assert asyncio.run(_prepare("서울 4일 뒤 날씨 알려 줘", now=now)) is None


def test_empty_or_missing_values_fall_back_to_search(monkeypatch) -> None:
    monkeypatch.setenv("PADIEM_CHAT_KMA_SERVICE_KEY", KEY)
    _install_http(monkeypatch, lambda_missing_handler)
    provider = SearchProvider()
    now = datetime(2026, 12, 28, 12, 0, tzinfo=KST)
    plan = _auto(_service(provider, now), "서울 오늘 날씨 알려 줘")
    assert plan.prepared is not None
    assert provider.search_queries == ["서울 오늘 날씨 알려 줘"]
    assert "기상청 단기예보" not in plan.prepared.context


async def lambda_missing_handler(request):
    params = request.url.params
    return real_httpx.Response(200, json=_payload(
        _items(params["nx"], params["ny"], missing=True)
    ))


def test_missing_key_timeout_malformed_and_redirect_fall_back_to_search(monkeypatch) -> None:
    now = datetime(2026, 12, 28, 12, 0, tzinfo=KST)
    monkeypatch.delenv("PADIEM_CHAT_KMA_SERVICE_KEY", raising=False)
    requests = _install_http(monkeypatch, _ok_handler)
    provider = SearchProvider()
    plan = _auto(_service(provider, now), "서울 오늘 날씨 알려 줘")
    assert plan.prepared is not None and provider.search_queries == ["서울 오늘 날씨 알려 줘"]
    assert requests == []

    monkeypatch.setenv("PADIEM_CHAT_KMA_SERVICE_KEY", KEY)
    module = _wf()
    monkeypatch.setattr(module, "KMA_REQUEST_TIMEOUT_SECONDS", 0.05)

    async def slow_handler(request):
        await asyncio.sleep(0.2)
        return real_httpx.Response(200, json=_payload(_items("60", "127")))

    _install_http(monkeypatch, slow_handler)
    provider = SearchProvider()
    plan = _auto(_service(provider, now), "서울 오늘 날씨 알려 줘")
    assert provider.search_queries == ["서울 오늘 날씨 알려 줘"]

    async def bad_handler(request):
        return real_httpx.Response(200, text="not-json")

    _install_http(monkeypatch, bad_handler)
    provider = SearchProvider()
    _auto(_service(provider, now), "서울 오늘 날씨 알려 줘")
    assert provider.search_queries == ["서울 오늘 날씨 알려 줘"]

    async def redirect_handler(request):
        return real_httpx.Response(302, headers={"location": "https://example.com/"})

    redirects = _install_http(monkeypatch, redirect_handler)
    provider = SearchProvider()
    _auto(_service(provider, now), "서울 오늘 날씨 알려 줘")
    assert provider.search_queries == ["서울 오늘 날씨 알려 줘"]
    assert len(redirects) == 1


def test_key_never_appears_in_evidence_errors_or_logs(monkeypatch, caplog, capsys) -> None:
    monkeypatch.setenv("PADIEM_CHAT_KMA_SERVICE_KEY", KEY)
    _install_http(monkeypatch, _ok_handler)
    now = datetime(2026, 12, 28, 12, 0, tzinfo=KST)
    prepared = asyncio.run(_prepare("광주 내일 날씨 알려 줘", now=now))
    assert prepared is not None
    evidence = prepared.evidence[0]
    public = json.dumps(public_evidence([evidence]), ensure_ascii=False)
    assert KEY not in prepared.context and KEY not in public
    assert evidence.url == SOURCE_URL and "serviceKey" not in (evidence.url or "")

    async def error_handler(request):
        return real_httpx.Response(200, json={"response": {
            "header": {"resultCode": "30", "resultMsg": f"bad key {KEY}"},
        }})

    _install_http(monkeypatch, error_handler)
    caplog.set_level(logging.DEBUG)
    module = _wf()
    module.clear_weather_cache()
    assert asyncio.run(_prepare("광주 내일 날씨 알려 줘", now=now)) is None
    captured = capsys.readouterr()
    assert KEY not in caplog.text and KEY not in captured.out and KEY not in captured.err


def test_forecast_skips_search_provider_in_auto_and_complete_paths(monkeypatch) -> None:
    monkeypatch.setenv("PADIEM_CHAT_KMA_SERVICE_KEY", KEY)
    _install_http(monkeypatch, _ok_handler)
    now = datetime(2026, 12, 28, 12, 0, tzinfo=KST)
    provider = SearchProvider()
    plan = _auto(_service(provider, now), "광주 내일 날씨 알려 줘")
    assert plan.prepared is not None and "기상청 단기예보" in plan.prepared.context
    assert provider.search_queries == [] and provider.fetch_urls == []

    model = Model()
    service = GroundedChatService(model, provider, clock=lambda: now)
    result = asyncio.run(service.complete(
        [{"role": "user", "content": "광주 내일 날씨 알려 줘"}],
        skill=get_task_mode(), tool=get_tool_presentation("web_search"),
        tool_input=None, additional_system_context="BASE",
    ))
    assert result["answer"] == "answered"
    assert result["answer_status"] == "answered_with_evidence"
    assert "기상청 단기예보" in model.contexts[-1]
    assert provider.search_queries == [] and provider.fetch_urls == []


def test_five_non_forecast_weather_questions_never_call_weather_api(monkeypatch) -> None:
    monkeypatch.setenv("PADIEM_CHAT_KMA_SERVICE_KEY", KEY)
    requests = _install_http(monkeypatch, _ok_handler)
    now = datetime(2026, 12, 28, 12, 0, tzinfo=KST)
    for question in (
        "날씨 앱 만들어 줘",
        "날씨가 매출에 주는 영향 찾아 줘",
        "서울 날씨 앱 만들어 줘",
        "서울 날씨가 매출에 주는 영향 찾아 줘",
        "날씨 좋다",
    ):
        assert asyncio.run(_prepare(question, now=now)) is None
    assert requests == []


def test_non_weather_question_makes_zero_outside_requests(monkeypatch) -> None:
    monkeypatch.setenv("PADIEM_CHAT_KMA_SERVICE_KEY", KEY)
    requests = _install_http(monkeypatch, _ok_handler)
    now = datetime(2026, 12, 28, 12, 0, tzinfo=KST)
    for question in ("오늘 환율 얼마야?", "오늘 뉴스 알려 줘"):
        provider = SearchProvider()
        _auto(_service(provider, now), question)
    assert requests == []


def test_region_missing_or_ambiguous_keeps_search_behavior(monkeypatch) -> None:
    monkeypatch.setenv("PADIEM_CHAT_KMA_SERVICE_KEY", KEY)
    requests = _install_http(monkeypatch, _ok_handler)
    now = datetime(2026, 12, 28, 12, 0, tzinfo=KST)
    for question in ("내일 날씨 알려 줘", "중구 내일 날씨 알려 줘"):
        provider = SearchProvider()
        plan = _auto(_service(provider, now), question)
        assert plan.prepared is not None
        assert provider.search_queries == [question]
    assert requests == []


def test_file_first_and_non_search_questions_skip_forecast(monkeypatch) -> None:
    monkeypatch.setenv("PADIEM_CHAT_KMA_SERVICE_KEY", KEY)
    requests = _install_http(monkeypatch, _ok_handler)
    now = datetime(2026, 12, 28, 12, 0, tzinfo=KST)
    provider = SearchProvider()

    async def has_file(decision):
        return True

    plan = _auto(_service(provider, now), "광주 내일 날씨 알려 줘", file_first=has_file)
    assert plan.prepared is None and provider.search_queries == []
    plan = _auto(_service(provider, now), "내일 회의에서 할 인사말 써 줘")
    assert plan.searched is False and provider.search_queries == []
    assert requests == []
