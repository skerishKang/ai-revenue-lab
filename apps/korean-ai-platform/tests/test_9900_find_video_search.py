"""Find video search uses a fake HTTP transport, never external requests."""
from __future__ import annotations

import asyncio
import json
import logging

import httpx
import pytest

from app.pilot.lovetree_assistant_find import run_find
from app.pilot import lovetree_assistant_runtime as runtime
from padiem_ai_core.tier_limits import limits_for_admin
from padiem_ai_core.web_runtime import DaumWebProvider, WebRuntimeConfig, WebRuntimeError

QUERY = "private-query-sentinel"
TITLE = "private-title-sentinel"
VIDEO = "https://www.youtube.com/watch?v=abc123DEF45"
EXCLUDED_VIDEO = "https://youtu.be/xyz987ABC65"
FIND = {"find": {"query": QUERY, "locale": "ko", "context": {},
                 "limits": {"max_results": 8}, "exclude_video_ids": ["xyz987ABC65"]}}


class Completion:
    def __init__(self):
        self.calls = []

    async def __call__(self, *, system, user):
        self.calls.append((system, user))
        if len(self.calls) == 1:
            return json.dumps({"queries": [QUERY]})
        return json.dumps({"results": [{"url": VIDEO, "why": "match"}]})


def make_search(monkeypatch, handler):
    import padiem_ai_core.web_runtime as web

    provider = DaumWebProvider(
        WebRuntimeConfig(provider="daum", daum_rest_api_key="fake-key"),
        httpx.MockTransport(handler),
    )
    monkeypatch.setenv(runtime.LOVETREE_WEB_PROVIDER_ENV, "mock")
    monkeypatch.setattr(web, "create_web_provider", lambda config: provider)
    search = runtime.lovetree_web_search()
    assert search is not None
    return search, provider


def test_video_transport_supplies_candidates_with_private_numeric_log(monkeypatch, caplog):
    requests = []

    def handler(request):
        requests.append(request)
        documents = [{"url": "https://example.test/article", "title": "web"}]
        if request.url.path == "/v2/search/vclip":
            documents = [
                {"url": VIDEO, "title": TITLE, "author": "channel"},
                {"url": "https://example.test/video", "title": "non-video-host"},
                {"url": EXCLUDED_VIDEO, "title": "excluded"},
            ]
        return httpx.Response(200, json={"documents": documents})

    search, provider = make_search(monkeypatch, handler)
    async def web_only(query, limit):
        return await provider.search(query, limit=min(limit, limits_for_admin(False).web_search_results))

    complete_web = Completion()
    web_answer = asyncio.run(run_find(FIND, complete=complete_web, search=web_only))
    assert web_answer["results"] == []
    assert len(complete_web.calls) == 1
    complete = Completion()
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="korean-ai-platform.pilot.lovetree-assistant"):
        answer = asyncio.run(run_find(FIND, complete=complete, search=search))
    assert answer["status"] == "ok"
    assert [item["url"] for item in answer["results"]] == [VIDEO]
    assert len(complete.calls) == 2
    assert requests[-1].url.path == "/v2/search/vclip"
    assert requests[-1].url.params["size"] == str(limits_for_admin(False).web_search_results)
    assert requests[-1].headers["authorization"] == "KakaoAK fake-key"
    records = [record.getMessage() for record in caplog.records
               if record.getMessage().startswith("lovetree_find_search ")]
    assert records == ["lovetree_find_search queries=1 search_ok=1 docs=3 youtube=2 excluded=1 selected=1"]
    assert QUERY not in records[0] and TITLE not in records[0] and VIDEO not in records[0]
    assert "example.test" not in records[0]


def test_empty_video_results_are_logged(monkeypatch, caplog):
    def handler(request):
        return httpx.Response(200, json={"documents": []})

    search, _ = make_search(monkeypatch, handler)
    with caplog.at_level(logging.INFO, logger="korean-ai-platform.pilot.lovetree-assistant"):
        answer = asyncio.run(run_find(FIND, complete=Completion(), search=search))
    assert answer["results"] == []
    records = [r.getMessage() for r in caplog.records if r.getMessage().startswith("lovetree_find_search ")]
    assert records == ["lovetree_find_search queries=1 search_ok=1 docs=0 youtube=0 excluded=0 selected=0"]


def test_video_search_failure_keeps_search_failed(monkeypatch, caplog):
    def handler(request):
        return httpx.Response(429, json={"message": "private upstream"})

    search, _ = make_search(monkeypatch, handler)
    with caplog.at_level(logging.INFO, logger="korean-ai-platform.pilot.lovetree-assistant"):
        answer = asyncio.run(run_find(FIND, complete=Completion(), search=search))
    assert answer["status"] == "unavailable"
    assert "reason=search_failed" in caplog.text
    assert "private upstream" not in caplog.text
    records = [r.getMessage() for r in caplog.records if r.getMessage().startswith("lovetree_find_search ")]
    assert records == ["lovetree_find_search queries=1 search_ok=0 docs=0 youtube=0 excluded=0 selected=0"]


def test_other_provider_falls_back_to_web_search(monkeypatch):
    import padiem_ai_core.web_runtime as web

    class WebOnly:
        async def search(self, query, limit):
            assert query == QUERY
            assert limit == limits_for_admin(False).web_search_results
            return []

    monkeypatch.setenv(runtime.LOVETREE_WEB_PROVIDER_ENV, "mock")
    monkeypatch.setattr(web, "create_web_provider", lambda config: WebOnly())
    search = runtime.lovetree_web_search()
    assert search is not None
    assert asyncio.run(search(QUERY, limit=10)) == []


@pytest.mark.parametrize(("status", "code"), [
    (401, "web_auth"), (403, "web_auth"), (429, "web_busy"),
    (500, "web_unavailable"), (404, "web_request_failed"),
])
def test_video_transport_normalizes_http_errors(status, code):
    def handler(request):
        assert request.url.path == "/v2/search/vclip"
        return httpx.Response(status, json={"message": "private upstream"})

    provider = DaumWebProvider(
        WebRuntimeConfig(provider="daum", daum_rest_api_key="fake-key"),
        httpx.MockTransport(handler),
    )
    with pytest.raises(WebRuntimeError) as error:
        asyncio.run(provider.search_video(QUERY, limit=3))
    assert error.value.code == code
    assert "private upstream" not in str(error.value)


def test_video_transport_rejects_malformed_and_oversize_data(monkeypatch):
    import padiem_ai_core.web_runtime as web

    def malformed(request):
        return httpx.Response(200, json={"documents": {}})

    provider = DaumWebProvider(
        WebRuntimeConfig(provider="daum", daum_rest_api_key="fake-key"),
        httpx.MockTransport(malformed),
    )
    with pytest.raises(WebRuntimeError) as error:
        asyncio.run(provider.search_video(QUERY, limit=3))
    assert error.value.code == "web_malformed"

    monkeypatch.setattr(web, "MAX_PROVIDER_RESPONSE_BYTES", 8)
    provider._transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b"x" * 9))
    with pytest.raises(WebRuntimeError) as error:
        asyncio.run(provider.search_video(QUERY, limit=3))
    assert error.value.code == "web_response_too_large"
