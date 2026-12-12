"""lovetree_assistant find 모드: 말로 찾기 (가짜 모델·가짜 검색 공급자로만).

계약: 요청 find.query/context/exclude_video_ids/limits →
응답 {"ok":true,"results":[{url,title,channel,why}],"queries_used":[…],
"partial":bool}. 유튜브 영상 주소만 정규화해 돌려주고, 모델이 지어낸 주소는
버린다. 검색 호출은 최대 3번, 시간 예산 초과 시 partial, 설정이 없으면
find_unavailable, query 비움+context 없음은 400 find_invalid_request.
한도는 다른 모드와 같은 하루 공용 카운터에서 find 1회 = 1회로 센다.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot import lovetree_assistant_find as find_module
from app.pilot.lovetree_assistant import (
    InMemoryLovetreeLedger,
    LovetreeAssistantModel,
    LovetreeAssistantService,
)
from app.pilot.scout_draft_runtime import SCOUT_CLIENT_KEY_ENV

FAKE_SECRET = "shared-client-only-fake-secret-never-a-real-key-0123456789"
USER_HASH = "b" * 64
AUTH = {"x-padiem-app-id": "lovetree", "x-padiem-app-key": FAKE_SECRET}
PATH = "/api/pilot/v1/tasks/lovetree_assistant"
VID_A = "a" * 11
VID_B = "b" * 11
VID_C = "c" * 11
URL_A = f"https://www.youtube.com/watch?v={VID_A}"
URL_B = f"https://www.youtube.com/watch?v={VID_B}"
URL_C = f"https://www.youtube.com/watch?v={VID_C}"


def ev(url, title="제목", channel="채널", snippet="설명"):
    return SimpleNamespace(url=url, title=title, channel=channel, snippet=snippet)


class FakeComplete:
    """응답 큐를 순서대로 돌려주는 가짜 모델. (딜레이 초, 응답) 도 허용."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.last_rank = 1
        self.last_attempts = []

    async def __call__(self, *, system, user):
        self.calls.append({"system": system, "user": user})
        item = self.responses.pop(0)
        if isinstance(item, tuple):
            delay, item = item
            await asyncio.sleep(delay)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, str):
            return item
        return json.dumps(item, ensure_ascii=False)


class FakeSearch:
    def __init__(self, by_query):
        self.by_query = by_query
        self.calls = []

    async def __call__(self, query, limit=5):
        self.calls.append(query)
        item = self.by_query[query]
        if isinstance(item, tuple):
            delay, item = item
            await asyncio.sleep(delay)
        if isinstance(item, Exception):
            raise item
        return item


def make_service(monkeypatch, *, complete_responses, search_by_query=None,
                 daily_limit=20, with_search=True):
    monkeypatch.setenv(SCOUT_CLIENT_KEY_ENV, FAKE_SECRET)
    complete = FakeComplete(complete_responses)
    search = FakeSearch(search_by_query or {}) if with_search else None
    model = LovetreeAssistantModel(
        complete, json_complete=complete, rank_source=complete,
        find_search=search,
    )
    service = LovetreeAssistantService(model, InMemoryLovetreeLedger(),
                                       daily_limit=daily_limit)
    return service, complete, search


def find_request(**find_overrides):
    find = {"query": "2019 콘서트에서 부른 봄날 직캠", "locale": "ko"}
    find.update(find_overrides)
    return {"mode": "find", "find": find, "user_hash": USER_HASH}


def run(service, body):
    return asyncio.run(service.assist(body))


def selection(*items):
    return {"results": [{"url": url, "why": why} for url, why in items]}


def test_find_ok_contract_shape_and_normalization(monkeypatch):
    service, complete, search = make_service(
        monkeypatch,
        complete_responses=[
            {"queries": ["봄날 직캠 2019 콘서트"]},
            selection(
                (f"https://youtu.be/{VID_B}", "2019 콘서트 직캠으로 보인다"),
                (URL_A, "봄날 공연 영상"),
                ("https://www.youtube.com/watch?v=zzzzzzzzzzz", "지어낸 주소"),
            ),
        ],
        search_by_query={"봄날 직캠 2019 콘서트": [
            ev(f"https://www.youtube.com/watch?v={VID_A}&t=42s", "봄날 라이브", "공연 채널"),
            ev(f"https://youtu.be/{VID_A}", "봄날 라이브 (다른 주소형)"),
            ev(f"https://www.youtube.com/shorts/{VID_B}", "봄날 직캠 쇼츠", "팬 채널"),
            ev("https://www.youtube.com/playlist?list=PL123", "재생목록"),
            ev("https://example.com/watch?v=" + "d" * 11, "다른 사이트 영상"),
            ev(f"https://www.youtube.com/channel/UC{VID_C}", "채널 주소"),
        ]},
    )
    answer = run(service, find_request())
    assert answer == {
        "ok": True,
        "results": [
            {"url": URL_B, "title": "봄날 직캠 쇼츠", "channel": "팬 채널",
             "why": "2019 콘서트 직캠으로 보인다"},
            {"url": URL_A, "title": "봄날 라이브", "channel": "공연 채널",
             "why": "봄날 공연 영상"},
        ],
        "queries_used": ["봄날 직캠 2019 콘서트"],
        "partial": False,
    }
    assert search.calls == ["봄날 직캠 2019 콘서트"]


def test_find_empty_query_with_moment_context_uses_context(monkeypatch):
    service, complete, _ = make_service(
        monkeypatch,
        complete_responses=[
            {"queries": ["봄날 다른 무대 라이브"]},
            selection((URL_A, "다른 무대 영상")),
        ],
        search_by_query={"봄날 다른 무대 라이브": [ev(URL_A)]},
    )
    body = find_request(query="", context={
        "moment": {"title": "봄날", "video_title": "봄날 콘서트 영상",
                   "channel": "공연 채널", "tags": ["봄날", "콘서트"]},
    })
    answer = run(service, body)
    assert answer["ok"] is True
    assert answer["results"][0]["url"] == URL_A
    first_user = json.loads(complete.calls[0]["user"])
    assert first_user["context"]["moment"]["video_title"] == "봄날 콘서트 영상"


def test_find_empty_query_and_no_context_is_invalid(monkeypatch):
    monkeypatch.setenv(SCOUT_CLIENT_KEY_ENV, FAKE_SECRET)
    app = create_app()
    service, _, _ = make_service(monkeypatch, complete_responses=[])
    app.state.lovetree_assistant_service = service
    client = TestClient(app)
    response = client.post(PATH, json=find_request(query=""), headers=AUTH)
    assert response.status_code == 400
    assert response.json() == {"ok": False, "error": "find_invalid_request"}


def test_find_exclude_ids_and_max_results(monkeypatch):
    service, _, _ = make_service(
        monkeypatch,
        complete_responses=[
            {"queries": ["봄날"]},
            selection((URL_A, "가"), (URL_B, "나"), (URL_C, "다")),
        ],
        search_by_query={"봄날": [ev(URL_A), ev(URL_B), ev(URL_C)]},
    )
    body = find_request(exclude_video_ids=[VID_B], limits={"max_results": 2})
    answer = run(service, body)
    assert [r["url"] for r in answer["results"]] == [URL_A, URL_C]


def test_find_max_results_server_cap(monkeypatch):
    vids = [chr(ord("a") + i) * 11 for i in range(10)]
    urls = [f"https://youtu.be/{vid}" for vid in vids]
    service, _, _ = make_service(
        monkeypatch,
        complete_responses=[
            {"queries": ["봄날"]},
            selection(*[(u, str(i)) for i, u in enumerate(urls)]),
        ],
        search_by_query={"봄날": [ev(u) for u in urls]},
    )
    answer = run(service, find_request(limits={"max_results": 99}))
    assert len(answer["results"]) == 8


def test_find_search_calls_capped_at_three(monkeypatch):
    queries = [f"검색어 {i}" for i in range(5)]
    service, _, search = make_service(
        monkeypatch,
        complete_responses=[{"queries": queries}, selection((URL_A, "가"))],
        search_by_query={q: [ev(URL_A)] for q in queries},
    )
    answer = run(service, find_request())
    assert len(search.calls) == 3
    assert answer["queries_used"] == queries[:3]


def test_find_timeout_returns_partial_results(monkeypatch):
    monkeypatch.setattr(find_module, "LOVETREE_FIND_BUDGET_SECONDS", 0.25)
    service, complete, _ = make_service(
        monkeypatch,
        complete_responses=[{"queries": ["빠른 검색", "느린 검색"]}],
        search_by_query={
            "빠른 검색": [ev(URL_A, "첫 결과")],
            "느린 검색": (5.0, [ev(URL_B, "늦은 결과")]),
        },
    )
    answer = run(service, find_request())
    assert answer["ok"] is True
    assert answer["partial"] is True
    assert [r["url"] for r in answer["results"]] == [URL_A]
    assert answer["results"][0]["why"] == ""
    assert len(complete.calls) == 1


def test_find_without_search_provider_is_unavailable(monkeypatch):
    service, _, _ = make_service(monkeypatch, complete_responses=[], with_search=False)
    answer = run(service, find_request())
    assert answer == {"ok": False, "error": "find_unavailable"}


def test_find_all_searches_failing_is_unavailable(monkeypatch):
    service, _, _ = make_service(
        monkeypatch,
        complete_responses=[{"queries": ["봄날"]}],
        search_by_query={"봄날": RuntimeError("provider down")},
    )
    answer = run(service, find_request())
    assert answer == {"ok": False, "error": "find_unavailable"}


def test_find_no_candidates_is_ok_empty(monkeypatch):
    service, complete, _ = make_service(
        monkeypatch,
        complete_responses=[{"queries": ["없는 영상"]}],
        search_by_query={"없는 영상": []},
    )
    answer = run(service, find_request())
    assert answer == {"ok": True, "results": [],
                      "queries_used": ["없는 영상"], "partial": False}
    assert len(complete.calls) == 1


def test_find_query_model_failure_falls_back_to_user_query(monkeypatch):
    service, _, search = make_service(
        monkeypatch,
        complete_responses=[RuntimeError("model down"), selection((URL_A, "가"))],
        search_by_query={"2019 콘서트에서 부른 봄날 직캠": [ev(URL_A)]},
    )
    answer = run(service, find_request())
    assert answer["ok"] is True
    assert search.calls == ["2019 콘서트에서 부른 봄날 직캠"]


def test_find_free_counts_one_and_max_is_unlimited(monkeypatch):
    responses = [{"queries": ["봄날"]}, selection((URL_A, "가"))] * 3
    service, _, search = make_service(
        monkeypatch, complete_responses=list(responses),
        search_by_query={"봄날": [ev(URL_A)]}, daily_limit=1,
    )
    first = run(service, find_request())
    assert first["ok"] is True
    second = run(service, find_request())
    assert second == {"ok": False, "error": "find_limited"}
    assert len(search.calls) == 1
    maxed = run(service, {**find_request(), "user_tier": "max"})
    assert maxed["ok"] is True
    assert len(search.calls) == 2
