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
from app.chat_search_dates import search_date_note
from app.evidence import Evidence
from app.grounding import GroundedChatService
from app.public_chat import public_evidence
from app.task_modes import get_task_mode
from app.tool_presentations import get_tool_presentation
from pathlib import Path
import re

DATA_PATH = Path(__file__).resolve().parents[1] / "app" / "kma_grid_regions.tsv"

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


def _tsv_rows():
    rows = []
    for line in DATA_PATH.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) == 5:
            rows.append((parts[0], parts[1], parts[2], int(parts[3]), int(parts[4])))
    return rows


def _row(sido, sigungu="", dong=""):
    for row in _tsv_rows():
        if row[0] == sido and row[1] == sigungu and row[2] == dong:
            return row
    raise AssertionError((sido, sigungu, dong))


def test_region_lookup_examples_alias_and_ambiguous_names() -> None:
    module = _wf()
    gwangju = module.resolve_region("광주 내일 날씨 알려 줘")
    assert gwangju is not None and (gwangju.x, gwangju.y) == _row(
        "전남광주통합특별시", "서구", "치평동")[3:5]
    assert (gwangju.x, gwangju.y) != _row("전남광주통합특별시")[3:5]
    assert gwangju.label == "광주(전남광주통합특별시)"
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
    assert request.url.params["nx"] == "58" and request.url.params["ny"] == "74"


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


def _split_city_expected(sido, city):
    children = [
        row for row in _tsv_rows()
        if row[0] == sido and row[2] == "" and row[1].startswith(city)
        and row[1] != city and re.fullmatch(re.escape(city) + r".+구", row[1])
    ]
    avg_x = sum(row[3] for row in children) / len(children)
    avg_y = sum(row[4] for row in children) / len(children)
    best = sorted(children, key=lambda row: (
        (row[3] - avg_x) * (row[3] - avg_x) + (row[4] - avg_y) * (row[4] - avg_y),
        row[3], row[4], row[1],
    ))[0]
    return best[3], best[4]


def test_region_table_examples_alias_short_names_and_false_words() -> None:
    module = _wf()
    gwangju_cheongpyeong = _row("전남광주통합특별시", "서구", "치평동")[3:5]
    unified = _row("전남광주통합특별시")[3:5]
    seogu = _row("전남광주통합특별시", "서구")[3:5]
    cases = [
        ("광주 내일 날씨", "광주(전남광주통합특별시)", gwangju_cheongpyeong),
        ("광주광역시 내일 날씨", "광주(전남광주통합특별시)", gwangju_cheongpyeong),
        ("광주 서구 내일 날씨", "전남광주통합특별시 서구", seogu),
        ("광산구 내일 날씨", "전남광주통합특별시 광산구", _row("전남광주통합특별시", "광산구")[3:5]),
        ("전남 내일 날씨", "전남광주통합특별시", unified),
        ("전라남도 내일 날씨", "전남광주통합특별시", unified),
        ("전남광주통합특별시 내일 날씨", "전남광주통합특별시", unified),
        ("경기도 광주 내일 날씨", "경기도 광주시", _row("경기도", "광주시")[3:5]),
        ("경기 광주시 내일 날씨", "경기도 광주시", _row("경기도", "광주시")[3:5]),
        ("여수 내일 날씨", "전남광주통합특별시 여수시", _row("전남광주통합특별시", "여수시")[3:5]),
        ("목포 내일 날씨", "전남광주통합특별시 목포시", _row("전남광주통합특별시", "목포시")[3:5]),
        ("순천 내일 날씨", "전남광주통합특별시 순천시", _row("전남광주통합특별시", "순천시")[3:5]),
        ("전주 내일 날씨", "전북특별자치도 전주시", _split_city_expected("전북특별자치도", "전주시")),
        ("춘천 내일 날씨", "강원특별자치도 춘천시", _row("강원특별자치도", "춘천시")[3:5]),
        ("수원 내일 날씨", "경기도 수원시", _split_city_expected("경기도", "수원시")),
        ("수원 영통구 내일 날씨", "경기도 수원시영통구", _row("경기도", "수원시영통구")[3:5]),
        ("창원 내일 날씨", "경상남도 창원시", _split_city_expected("경상남도", "창원시")),
        ("청주 내일 날씨", "충청북도 청주시", _split_city_expected("충청북도", "청주시")),
        ("제주 내일 날씨", "제주특별자치도", _row("제주특별자치도")[3:5]),
        ("세종 내일 날씨", "세종특별자치시", _row("세종특별자치시")[3:5]),
        ("강릉 내일 날씨", "강원특별자치도 강릉시", _row("강원특별자치도", "강릉시")[3:5]),
        ("울릉도 내일 날씨", "경상북도 울릉군", _row("경상북도", "울릉군")[3:5]),
        ("해남 내일 날씨", "전남광주통합특별시 해남군", _row("전남광주통합특별시", "해남군")[3:5]),
        ("해운대 내일 날씨", "부산광역시 해운대구", _row("부산광역시", "해운대구")[3:5]),
        ("강남 내일 날씨", "서울특별시 강남구", _row("서울특별시", "강남구")[3:5]),
        ("대구 중구 내일 날씨", "대구광역시 중구", _row("대구광역시", "중구")[3:5]),
        ("인천공항 날씨", "인천광역시", _row("인천광역시")[3:5]),
    ]
    for question, label, coords in cases:
        region = module.resolve_region(question)
        assert region is not None, question
        assert region.label == label, (question, region.label)
        assert (region.x, region.y) == coords, (question, region.x, region.y)
    for question in (
        "고성 내일 날씨", "중구 내일 날씨", "도쿄 날씨",
        "이동할 때", "사직서", "중요한", "운동하기", "고성을 질렀어",
        "서울에서 부산 가는데",
    ):
        assert module.resolve_region(question) is None, question
    assert gwangju_cheongpyeong != unified


def test_all_official_region_names_never_resolve_to_another_region() -> None:
    module = _wf()
    rows = _tsv_rows()
    for row in [item for item in rows if item[1] == "" and item[2] == ""]:
        region = module.resolve_region(f"{row[0]} 내일 날씨")
        assert region is not None and region.label == row[0], row[0]
        assert (region.x, region.y) == (row[3], row[4]), row[0]

    level2 = [item for item in rows if item[1] and item[2] == ""]
    by_name = {}
    for item in level2:
        by_name.setdefault(item[1], []).append(item)
    unresolved = []
    for name, matches in by_name.items():
        region = module.resolve_region(f"{name} 내일 날씨")
        if len(matches) > 1:
            assert region is None
            unresolved.append(name)
            continue
        match = matches[0]
        assert region is not None, name
        assert (region.x, region.y) == (match[3], match[4]), (name, region.label)
        assert match[1] in region.label, (name, region.label)

    split = {}
    for sido, sigungu, dong, _x, _y in level2:
        found = re.fullmatch(r"(.+?시)(.+구)", sigungu)
        if found and sigungu == found.group(1):
            continue
        if found:
            split.setdefault((sido, found.group(1)), []).append(sigungu)
    for sido, city in split:
        if any(item[0] == sido and item[1] == city for item in level2):
            continue
        region = module.resolve_region(f"{city} 내일 날씨")
        assert region is not None and region.label == f"{sido} {city}", city
        assert (region.x, region.y) == _split_city_expected(sido, city), (sido, city)
    assert set(unresolved) == {"중구", "동구", "서구", "남구", "북구", "강서구", "고성군"}


def test_pagination_continues_until_total_count(monkeypatch) -> None:
    monkeypatch.setenv("PADIEM_CHAT_KMA_SERVICE_KEY", KEY)
    requests = []

    async def handler(request):
        params = request.url.params
        requests.append(params["pageNo"])
        nx, ny = params["nx"], params["ny"]
        if params["pageNo"] == "1":
            items = [
                _item(nx, ny, "20261228", "0600", "TMN", "-3"),
                _item(nx, ny, "20261228", "1500", "TMX", "4"),
                _item(nx, ny, "20261228", "0900", "SKY", "1"),
            ]
        else:
            items = [
                _item(nx, ny, "20261229", "0600", "TMN", "-2"),
                _item(nx, ny, "20261229", "1500", "TMX", "5"),
                _item(nx, ny, "20261229", "0900", "SKY", "3"),
            ]
        payload = {"response": {
            "header": {"resultCode": "00", "resultMsg": "NORMAL_SERVICE"},
            "body": {"items": {"item": items}, "totalCount": 6, "pageNo": int(params["pageNo"])},
        }}
        return real_httpx.Response(200, json=payload)

    _install_http(monkeypatch, handler)
    now = datetime(2026, 12, 28, 12, 0, tzinfo=KST)
    prepared = asyncio.run(_prepare("서울 내일 날씨 알려 줘", now=now))
    assert requests == ["1", "2"]
    assert prepared is not None
    assert "2026-12-29 (화)" in prepared.context
    assert "최고 기온: 5℃" in prepared.context


def test_next_page_failure_falls_back_to_search(monkeypatch) -> None:
    monkeypatch.setenv("PADIEM_CHAT_KMA_SERVICE_KEY", KEY)
    requests = []

    async def handler(request):
        params = request.url.params
        requests.append(params["pageNo"])
        nx, ny = params["nx"], params["ny"]
        if params["pageNo"] == "1":
            items = [
                _item(nx, ny, "20261228", "0600", "TMN", "-3"),
                _item(nx, ny, "20261228", "1500", "TMX", "4"),
                _item(nx, ny, "20261228", "0900", "SKY", "1"),
            ]
            payload = {"response": {
                "header": {"resultCode": "00", "resultMsg": "NORMAL_SERVICE"},
                "body": {"items": {"item": items}, "totalCount": 6},
            }}
            return real_httpx.Response(200, json=payload)
        return real_httpx.Response(500, text="page failed")

    _install_http(monkeypatch, handler)
    now = datetime(2026, 12, 28, 12, 0, tzinfo=KST)
    provider = SearchProvider()
    plan = _auto(_service(provider, now), "서울 오늘 날씨 알려 줘")
    assert requests == ["1", "2"]
    assert provider.search_queries == ["서울 오늘 날씨 알려 줘"]
    assert plan.prepared is not None


def test_partial_end_date_notes_last_forecast_hour(monkeypatch) -> None:
    monkeypatch.setenv("PADIEM_CHAT_KMA_SERVICE_KEY", KEY)

    async def handler(request):
        params = request.url.params
        nx, ny = params["nx"], params["ny"]
        items = []
        for day, times in (("20261228", ("0600", "1200", "1800", "2100")),
                           ("20261229", ("0600", "1200"))):
            for time in times:
                items.extend([
                    _item(nx, ny, day, time, "SKY", "1"),
                    _item(nx, ny, day, time, "PTY", "0"),
                    _item(nx, ny, day, time, "POP", "10"),
                ])
            items.extend([
                _item(nx, ny, day, "0600", "TMN", "1"),
                _item(nx, ny, day, "1500", "TMX", "7"),
            ])
        return real_httpx.Response(200, json=_payload(items))

    _install_http(monkeypatch, handler)
    now = datetime(2026, 12, 28, 12, 0, tzinfo=KST)
    prepared = asyncio.run(_prepare("서울 내일 날씨 알려 줘", now=now))
    assert prepared is not None
    assert "2026-12-29 (화)" in prepared.context
    assert "이 날짜는 12시까지만 예보가 있음" in prepared.context
    today = asyncio.run(_prepare("서울 오늘 날씨 알려 줘", now=now))
    assert today is not None
    assert "이 날짜는" not in today.context


def test_forecast_adds_weather_region_note_with_date_note_and_display_name(monkeypatch) -> None:
    monkeypatch.setenv("PADIEM_CHAT_KMA_SERVICE_KEY", KEY)
    _install_http(monkeypatch, _ok_handler)
    now = datetime(2026, 12, 28, 12, 0, tzinfo=KST)
    label = "광주(전남광주통합특별시)"
    region_note = _wf().weather_region_note(label)
    assert region_note == (
        "[날씨 지역] 이 예보는 질문의 말을 '광주(전남광주통합특별시)'으로 읽어 가져왔습니다. "
        "답의 첫머리에 이 지역 이름을 밝히세요. "
        "질문이 이 지역을 가리킨 것이 아니면(예: 운동 '수영', 사람 수 '이천 명') "
        "이 예보를 쓰지 말고 어느 지역인지 물으세요."
    )
    date_note = search_date_note(("2026-12-29",))
    provider = SearchProvider()
    plan = _auto(_service(provider, now), "광주 내일 날씨 알려 줘")
    assert plan.prepared is not None
    context = plan.prepared.context
    assert context.startswith("BASE\n\n")
    assert date_note in context and region_note in context
    assert context.index(date_note) < context.index(region_note)
    assert "[날씨 지역]" not in plan.prepared.evidence[0].snippet
    assert provider.search_queries == []

    model = Model()
    result = asyncio.run(GroundedChatService(model, provider, clock=lambda: now).complete(
        [{"role": "user", "content": "광주 내일 날씨 알려 줘"}],
        skill=get_task_mode(), tool=get_tool_presentation("web_search"),
        tool_input=None, additional_system_context="BASE",
    ))
    assert result["answer"] == "answered"
    assert date_note in model.contexts[-1] and region_note in model.contexts[-1]


def test_non_forecast_search_has_no_weather_region_note(monkeypatch) -> None:
    monkeypatch.setenv("PADIEM_CHAT_KMA_SERVICE_KEY", KEY)
    requests = _install_http(monkeypatch, _ok_handler)
    now = datetime(2026, 12, 28, 12, 0, tzinfo=KST)
    provider = SearchProvider()
    plan = _auto(_service(provider, now), "오늘 환율 얼마야?")
    assert plan.prepared is not None and provider.search_queries == ["오늘 환율 얼마야?"]
    assert search_date_note(("2026-12-28",)) in plan.prepared.context
    assert "[날씨 지역]" not in plan.prepared.context
    assert requests == []


def test_missing_key_keeps_date_note_only_and_search_behavior(monkeypatch) -> None:
    monkeypatch.delenv("PADIEM_CHAT_KMA_SERVICE_KEY", raising=False)
    requests = _install_http(monkeypatch, _ok_handler)
    now = datetime(2026, 12, 28, 12, 0, tzinfo=KST)
    provider = SearchProvider()
    plan = _auto(_service(provider, now), "광주 내일 날씨 알려 줘")
    assert plan.prepared is not None
    assert provider.search_queries == ["광주 내일 날씨 알려 줘"]
    assert search_date_note(("2026-12-29",)) in plan.prepared.context
    assert "[날씨 지역]" not in plan.prepared.context
    assert requests == []


def test_region_note_warns_when_question_merely_mentions_region_word(monkeypatch) -> None:
    monkeypatch.setenv("PADIEM_CHAT_KMA_SERVICE_KEY", KEY)
    _install_http(monkeypatch, _ok_handler)
    now = datetime(2026, 12, 28, 12, 0, tzinfo=KST)
    for question, label in (
        ("내일 수영 가도 될 날씨야?", "부산광역시 수영구"),
        ("내일 이천 명 오는데 날씨 괜찮아?", "경기도 이천시"),
    ):
        plan = _auto(_service(SearchProvider(), now), question)
        assert plan.prepared is not None
        assert _wf().weather_region_note(label) in plan.prepared.context
        assert "이 예보를 쓰지 말고 어느 지역인지 물으세요." in plan.prepared.context
