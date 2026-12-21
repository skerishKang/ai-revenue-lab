"""#10034: unknown member grade stays unavailable and web-usage recording does not disappear.

B1 — ``util_excel_routes._grade_for_caps``: a store error or unknown grade
answers the shared 503 ``member_grade_unavailable`` ("잠시 후 다시 시도해 주세요")
instead of lowering a paid member to the free upload cap. The screen already
shows the server sentence first (``util-excel.js`` ``serverOrLocal``).

B2 — ``grounding._CoreWebProviderAdapter._record_usage``: a failed usage
count is retried once; a second failure is logged and kept in a bounded
pending list that the next provider call retries before its own count. The
provider answer is never failed by recording. The production
``recorder_for_db`` now raises the store error to that adapter, while direct
``record_feature_usage`` callers keep their old swallow-and-log behaviour.
"""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest
from starlette.datastructures import QueryParams
from starlette.responses import JSONResponse

from app import feature_usage
from app import grounding
from app import util_excel_routes as excel
from _support.swallowed_failure_evidence import (
    BODY,
    assert_silent,
    broken,
    only_entry,
    records,
)

USER = "usr_" + "a" * 32

pytestmark = pytest.mark.asyncio


# --- B1. util_excel_routes._grade_for_caps ------------------------------------------

async def test_grade_success_and_verified_denial_are_unchanged_and_silent(monkeypatch, caplog):
    async def pro(request, user_id):
        return "pro"

    monkeypatch.setattr(excel, "verified_member_grade", pro)
    log = excel._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        assert await excel._grade_for_caps(SimpleNamespace(), USER) == "pro"
    assert_silent(caplog, log)

    denial = JSONResponse({"error": {"code": "member_grade_unavailable",
                                     "message": "잠시 후 다시 시도해 주세요"}}, status_code=503)

    async def denied(request, user_id):
        return denial

    monkeypatch.setattr(excel, "verified_member_grade", denied)
    with caplog.at_level(logging.WARNING, logger=log):
        assert await excel._grade_for_caps(SimpleNamespace(), USER) is denial
    assert_silent(caplog, log)


async def test_grade_lookup_failure_answers_unavailable_not_free(monkeypatch, caplog):
    monkeypatch.setattr(excel, "verified_member_grade", broken)
    log = excel._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        result = await excel._grade_for_caps(SimpleNamespace(), USER)
    assert isinstance(result, JSONResponse)
    assert result.status_code == 503
    assert json.loads(result.body) == {"error": {
        "code": "member_grade_unavailable",
        "message": "잠시 후 다시 시도해 주세요",
    }}
    entry = only_entry(
        caplog, log, event="util_excel_routes", stage="grade_for_caps")
    assert entry["at"].endswith(":broken")


@pytest.mark.parametrize("grade", [None, "", "unknown", "gold"])
async def test_unknown_grade_is_unavailable_not_free(monkeypatch, caplog, grade):
    async def unknown(request, user_id):
        return grade

    monkeypatch.setattr(excel, "verified_member_grade", unknown)
    log = excel._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        result = await excel._grade_for_caps(SimpleNamespace(), USER)
    assert isinstance(result, JSONResponse)
    assert result.status_code == 503
    assert json.loads(result.body)["error"]["code"] == "member_grade_unavailable"
    assert_silent(caplog, log)


async def test_review_route_returns_503_instead_of_continuing_with_free_cap(monkeypatch, caplog):
    monkeypatch.setattr(excel, "auth_ready", lambda request: True)
    monkeypatch.setattr(excel, "current_user_id", lambda request: USER)
    monkeypatch.setattr(excel, "verified_member_grade", broken)
    request = SimpleNamespace(
        headers={}, query_params=QueryParams(""), state=SimpleNamespace(),
        cookies={}, path_params={},
        app=SimpleNamespace(state=SimpleNamespace(
            settings=SimpleNamespace(conversion_max_bytes={"free": 1, "pro": 10000}),
            usage_gate=None, usage_gate_enforced=False,
        )),
    )
    log = excel._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await excel.util_excel_review(request)
    assert response.status_code == 503
    assert json.loads(response.body) == {"error": {
        "code": "member_grade_unavailable",
        "message": "잠시 후 다시 시도해 주세요",
    }}
    only_entry(caplog, log, event="util_excel_routes", stage="grade_for_caps")


# --- B2. grounding._CoreWebProviderAdapter._record_usage ----------------------------

class _Recorder:
    def __init__(self, actions=None):
        self.actions = list(actions or [])
        self.calls = []
        self.recorded = []

    async def __call__(self, feature):
        self.calls.append(feature)
        action = self.actions.pop(0) if self.actions else "ok"
        if isinstance(action, BaseException):
            raise action
        self.recorded.append(feature)


class _EmptyProvider:
    async def search(self, query, limit=5):
        return []

    async def fetch(self, url):
        raise AssertionError("fetch is not used here")


class _ExplodingDb:
    def prepare(self, sql):
        raise RuntimeError(BODY)


async def test_usage_record_success_is_unchanged_and_silent(caplog):
    recorder = _Recorder()
    adapter = grounding._CoreWebProviderAdapter(object(), recorder)
    log = grounding._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        await adapter._record_usage(feature_usage.WEB_SEARCH_OK)
    assert recorder.calls == [feature_usage.WEB_SEARCH_OK]
    assert adapter._pending_usage == []
    assert_silent(caplog, log)


async def test_usage_record_failure_retries_once_and_succeeds_silently(caplog):
    recorder = _Recorder([RuntimeError(BODY), "ok"])
    adapter = grounding._CoreWebProviderAdapter(object(), recorder)
    log = grounding._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        await adapter._record_usage(feature_usage.WEB_SEARCH_OK)
    assert recorder.calls == [feature_usage.WEB_SEARCH_OK, feature_usage.WEB_SEARCH_OK]
    assert recorder.recorded == [feature_usage.WEB_SEARCH_OK]
    assert adapter._pending_usage == []
    assert_silent(caplog, log)


async def test_usage_record_persistent_failure_logs_and_keeps_pending(caplog):
    recorder = _Recorder([RuntimeError(BODY), RuntimeError(BODY)])
    adapter = grounding._CoreWebProviderAdapter(object(), recorder)
    log = grounding._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        await adapter._record_usage(feature_usage.WEB_SEARCH_OK)
    assert recorder.calls == [feature_usage.WEB_SEARCH_OK, feature_usage.WEB_SEARCH_OK]
    assert recorder.recorded == []
    assert adapter._pending_usage == [feature_usage.WEB_SEARCH_OK]
    entry = only_entry(caplog, log, event="grounding", stage="usage_record")
    assert entry["at"].endswith(":__call__")


async def test_usage_record_next_call_reinserts_pending_before_new_count(caplog):
    recorder = _Recorder([
        RuntimeError(BODY), RuntimeError(BODY), "ok", "ok",
    ])
    adapter = grounding._CoreWebProviderAdapter(object(), recorder)
    log = grounding._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        await adapter._record_usage(feature_usage.WEB_SEARCH_OK)
        assert adapter._pending_usage == [feature_usage.WEB_SEARCH_OK]
        first_logs = records(caplog, log)
        assert len(first_logs) == 1
        await adapter._record_usage(feature_usage.WEB_SEARCH_FAILED)
    assert adapter._pending_usage == []
    assert recorder.recorded == [
        feature_usage.WEB_SEARCH_OK, feature_usage.WEB_SEARCH_FAILED,
    ]
    assert len(records(caplog, log)) == 1


async def test_usage_record_pending_list_is_bounded(monkeypatch, caplog):
    monkeypatch.setattr(grounding, "_PENDING_USAGE_LIMIT", 3)
    recorder = _Recorder()
    adapter = grounding._CoreWebProviderAdapter(object(), recorder)
    failed = [RuntimeError(BODY) for _ in range(2)]
    recorder.actions = failed * 5
    log = grounding._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        for feature in ("f1", "f2", "f3", "f4", "f5"):
            await adapter._record_usage(feature)
    assert adapter._pending_usage == ["f3", "f4", "f5"]


async def test_search_answer_succeeds_when_usage_store_is_broken(caplog):
    adapter = grounding._CoreWebProviderAdapter(_EmptyProvider(), _Recorder())
    adapter._usage_recorder.actions = [RuntimeError(BODY)] * 8
    log = grounding._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        assert await adapter.search("질문") == []
    assert adapter._pending_usage == [
        feature_usage.WEB_SEARCH_OK, feature_usage.WEB_SEARCH_ZERO,
    ]
    warnings = records(caplog, log)
    assert len(warnings) == 2
    assert all(json.loads(item.getMessage())["stage"] == "usage_record" for item in warnings)


async def test_production_recorder_raises_to_adapter_and_parks_pending(caplog):
    recorder = feature_usage.recorder_for_db(_ExplodingDb())
    assert recorder is not None
    adapter = grounding._CoreWebProviderAdapter(object(), recorder)
    log = grounding._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        await adapter._record_usage(feature_usage.WEB_SEARCH_OK)
    assert adapter._pending_usage == [feature_usage.WEB_SEARCH_OK]
    entry = only_entry(caplog, log, event="grounding", stage="usage_record")
    assert entry["at"].endswith(":prepare")


async def test_direct_record_feature_usage_still_swallows_with_legacy_log(caplog):
    with caplog.at_level(logging.WARNING, logger="app.feature_usage"):
        await feature_usage.record_feature_usage(_ExplodingDb(), feature_usage.WEB_SEARCH_OK)
    messages = [r for r in caplog.records if r.name == "app.feature_usage"]
    assert len(messages) == 1
    assert feature_usage.WEB_SEARCH_OK in messages[0].getMessage()
