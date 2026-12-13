"""lovetree_assistant unavailable/ledger reason logs must reach WARNING.

Production (deploy 590): a tree_tidy attempt logged outcome=success yet the
lovetree app received status unavailable with no reason line, and a find
attempt success was followed by lovetree_assistant_ledger_write_failed and
find_unavailable. The find lane returned unavailable silently, the ledger
failure line carried neither mode nor error type, and the reserve/model
error lines carried no error type. Content and keys are never logged;
only mode, a fixed reason code and the exception type name are.
"""
from __future__ import annotations

import asyncio
import json
import logging

from app.pilot.lovetree_assistant import (
    InMemoryLovetreeLedger,
    LovetreeAssistantModel,
    LovetreeAssistantService,
)
from app.pilot.lovetree_assistant_find import run_find

USER_HASH = "d" * 64

GOOD_CAPTURE = {
    "text": "영상의 분위기를 살려 제목을 짧게 다듬었어요. 원하는 칸만 검토하고 적용해 주세요.",
    "proposals": {"title": "봄날의 작은 공연", "tags": ["노래"], "tree_id": "tree-known"},
}


class FakeComplete:
    def __init__(self, result):
        self.result = result
        self.last_rank = 1
        self.last_attempts = []

    async def __call__(self, *, system, user):
        if isinstance(self.result, Exception):
            raise self.result
        if isinstance(self.result, str):
            return self.result
        return json.dumps(self.result, ensure_ascii=False)


class FailingRecordLedger(InMemoryLovetreeLedger):
    async def record(self, **_kwargs):
        raise RuntimeError("d1 write exploded: secret-token-123")


class FailingReserveLedger(InMemoryLovetreeLedger):
    async def reserve(self, **_kwargs):
        raise RuntimeError("d1 reserve exploded: secret-token-123")


def capture_request():
    return {
        "mode": "capture",
        "capture": {
            "video": {
                "url": "https://video.invalid/watch?v=public",
                "id": "video-public-001",
                "title": "공개 영상 제목",
                "channel": "공개 채널",
                "start_seconds": 12,
                "end_seconds": 48,
            },
            "draft": {
                "title": "지금 제목", "tags": ["기존 태그"],
                "memo": "메모", "tree_id": "tree-known",
            },
            "trees": [
                {"id": "tree-known", "name": "우리 나무",
                 "tags": ["노래"], "moment_count": 4},
            ],
        },
        "messages": [{"role": "user", "content": "대화 본문"}],
        "user_hash": USER_HASH,
    }


def find_request():
    return {
        "mode": "find",
        "find": {"query": "봄날 직캠", "locale": "ko"},
        "user_hash": USER_HASH,
    }


def make_service(result, *, ledger=None, find_search=None):
    fake = FakeComplete(result)
    model = LovetreeAssistantModel(
        fake, rank_source=fake, json_complete=fake, json_rank_source=fake,
        find_search=find_search,
    )
    return LovetreeAssistantService(model, ledger or InMemoryLovetreeLedger())


def run(service, body):
    return asyncio.run(service.assist(body))


async def _failing_search(query, limit):
    raise RuntimeError("search provider down: secret-token-123")


def test_find_search_all_failed_logs_reason(caplog):
    async def complete(*, system, user):
        return json.dumps({"queries": ["봄날 직캠"]})

    with caplog.at_level(logging.WARNING):
        answer = asyncio.run(run_find(
            {"find": {"query": "봄날 직캠", "locale": "ko",
                      "limits": {"max_results": 8}, "exclude_video_ids": []}},
            complete=complete, search=_failing_search))
    assert answer["status"] == "unavailable"
    assert "mode=find" in caplog.text and "reason=search_failed" in caplog.text
    assert "secret-token-123" not in caplog.text


def test_find_without_search_logs_reason(caplog):
    async def complete(*, system, user):
        return json.dumps({"queries": ["봄날 직캠"]})

    with caplog.at_level(logging.WARNING):
        answer = asyncio.run(run_find(
            {"find": {"query": "봄날 직캠", "locale": "ko",
                      "limits": {"max_results": 8}, "exclude_video_ids": []}},
            complete=complete, search=None))
    assert answer["status"] == "unavailable"
    assert "mode=find" in caplog.text
    assert "reason=web_search_unavailable" in caplog.text


def test_ledger_failure_logs_mode_and_error_type_and_keeps_answer(caplog):
    service = make_service(GOOD_CAPTURE, ledger=FailingRecordLedger())
    with caplog.at_level(logging.WARNING):
        answer = run(service, capture_request())
    assert answer["status"] == "ok"
    assert "lovetree_assistant_ledger_write_failed" in caplog.text
    assert "mode=capture" in caplog.text
    assert "error_type=RuntimeError" in caplog.text
    assert "secret-token-123" not in caplog.text


def test_reserve_failure_logs_error_type(caplog):
    service = make_service(GOOD_CAPTURE, ledger=FailingReserveLedger())
    # free tier applies the daily limit, so reserve runs (and fails closed).
    body = {**capture_request(), "user_tier": "free"}
    with caplog.at_level(logging.WARNING):
        answer = run(service, body)
    assert answer["status"] == "unavailable"
    assert "reason=quota_storage_unavailable" in caplog.text
    assert "error_type=RuntimeError" in caplog.text
    assert "secret-token-123" not in caplog.text


def test_model_error_logs_error_type(caplog):
    service = make_service(RuntimeError("provider exploded: secret-token-123"))
    with caplog.at_level(logging.WARNING):
        answer = run(service, capture_request())
    assert answer["status"] == "unavailable"
    assert "mode=capture" in caplog.text
    assert "reason=model_error" in caplog.text
    assert "error_type=RuntimeError" in caplog.text
    assert "secret-token-123" not in caplog.text


def test_find_service_unavailable_after_search_failure_logs_reason(caplog):
    service = make_service({"queries": ["봄날 직캠"]}, find_search=_failing_search)
    with caplog.at_level(logging.WARNING):
        answer = run(service, find_request())
    assert answer == {"ok": False, "error": "find_unavailable"}
    assert "mode=find" in caplog.text and "reason=search_failed" in caplog.text
