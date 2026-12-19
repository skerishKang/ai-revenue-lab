"""빈 봉투(JSON) 다음 순위 이동, 버린 개수 기록, find 검색 실패 기록, 장부 행.

운영 기록 재현: tidy 빈 봉투가 1순위로 성공해 제안 0개가 되고, tidy 거르기
버린 개수가 기록되지 않고, find 검색 실패에 오류 종류가 없고, find 장부 행이
특성 CHECK에 걸려 사라졌다. 응답 공급자는 전부 가짜다.
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging

import pytest

from app.local_runtime import SqliteLedger
from app.pilot import lovetree_assistant as contract
from app.pilot import tier_fallback
from app.pilot.lovetree_assistant import (
    InMemoryLovetreeLedger,
    LovetreeAssistantModel,
    LovetreeAssistantService,
    validate_lovetree_input,
)
from app.pilot.lovetree_assistant_runtime import (
    D1LovetreeStore,
    FormalFreeLovetreeClient,
)
from app.pilot.router_core import RouteDecision
from app.pilot.stream_types import StreamEvent

USER_HASH = "a" * 64
TIDY_REQUEST = {
    "mode": "tree_tidy",
    "tidy": {
        "tree": {"id": "tree-known", "name": "우리 나무"},
        "moments": [
            {"id": "moment-1", "title": "봄 공연", "note": "", "tags": []},
        ],
        "vocab": ["봄"],
        "limits": {"max_tags_per_moment": 5, "tag_max_chars": 24},
    },
    "user_hash": USER_HASH,
}
GOOD_TIDY = {
    "tag_proposals": [{"moment_id": "moment-1", "tags": ["봄", "노래"]}],
}
REVIEW_REQUEST = {
    "mode": "tree_review",
    "review": {
        "tree": {"id": "tree-known", "name": "우리 나무"},
        "branches": [{"id": "branch-song", "name": "노래 가지"}],
        "moments": [
            {"id": "moment-1", "title": "봄 공연", "tags": ["봄"],
             "branch_id": "branch-song"},
        ],
        "limits": {"max_moments": 40, "max_tags_per_moment": 3, "tag_max_chars": 24},
    },
    "user_hash": USER_HASH,
}
GOOD_REVIEW = {
    "findings": [
        {"kind": "tag_mismatch", "moment_ids": ["moment-1"],
         "branch_id": None, "reason": "태그가 맞지 않아요"},
    ],
    "proposals": [
        {"type": "tag_change", "moment_id": "moment-1", "tags": ["공연"]},
    ],
}
FIND_REQUEST = {
    "mode": "find",
    "find": {"query": "2019 콘서트 봄날 직캠", "locale": "ko"},
    "user_hash": USER_HASH,
}


def _stream(text: str):
    async def gen():
        yield StreamEvent(delta_content=text)
        yield StreamEvent(done=True)

    return gen()


def _decision(primary_id, fallback_ids):
    return RouteDecision(
        route_mode="manual",
        selected_provider="fake-provider",
        selected_model=primary_id,
        selected_upstream_model=f"up-{primary_id}",
        selected_route_id=f"platform:{primary_id}",
        reason_codes=["manual_selection"],
        fallback_allowed=bool(fallback_ids),
        eligible_fallback=[
            {
                "model_id": fallback,
                "upstream_model": f"up-{fallback}",
                "provider": "fake-provider",
                "platform_provider_id": "fake-provider",
                "route_id": f"platform:{fallback}",
                "reason": "owner_selected_tier_fallback",
            }
            for fallback in fallback_ids
        ],
        excluded_candidates=[],
        credential_available=True,
        credential_status="key_available",
        evidence_status="resolved_not_called",
        request_id="b14req_fake",
        provider_mode="live",
        credential_source="platform_secret",
        platform_provider_id="fake-provider",
    )


def install_rank_walk(monkeypatch):
    import app.pilot.router_core as router_core

    def fake_resolve(model_id, product_tier="free"):
        return _decision("free-primary-placeholder", ["free-fallback-placeholder"])

    monkeypatch.setattr(router_core, "resolve_manual_route", fake_resolve)
    monkeypatch.setattr(
        tier_fallback, "effective_tier_default", lambda: "free-primary-placeholder"
    )


def make_json_client(texts_by_model):
    def caller(**kwargs):
        return _stream(texts_by_model[kwargs["model_id"]])

    return FormalFreeLovetreeClient(caller=caller, lane="json")


def tidy_prompt(request=None):
    return contract.render_tidy_prompt(
        validate_lovetree_input(request or copy.deepcopy(TIDY_REQUEST)))


def review_prompt(request=None):
    return contract.render_review_prompt(
        validate_lovetree_input(request or copy.deepcopy(REVIEW_REQUEST)))


def test_tidy_empty_envelope_falls_through_to_next_rank(monkeypatch, caplog):
    install_rank_walk(monkeypatch)
    client = make_json_client({
        "free-primary-placeholder": '{"tag_proposals":[]}',
        "free-fallback-placeholder": json.dumps(GOOD_TIDY, ensure_ascii=False),
    })
    system, user = tidy_prompt()
    with caplog.at_level(logging.WARNING):
        text = asyncio.run(client.complete(system=system, user=user))
    assert json.loads(text) == GOOD_TIDY
    assert text.rank == 2
    assert [row["outcome"] for row in text.attempts] == ["too_short", "success"]
    assert "outcome=too_short" in caplog.text


def test_tidy_all_ranks_empty_envelope_returns_empty_answer(monkeypatch):
    install_rank_walk(monkeypatch)
    client = make_json_client({
        "free-primary-placeholder": '{"tag_proposals":[]}',
        "free-fallback-placeholder": '{"tag_proposals": []}',
    })
    system, user = tidy_prompt()
    text = asyncio.run(client.complete(system=system, user=user))
    assert json.loads(text) == {"tag_proposals": []}
    assert text.rank == 1
    assert [row["outcome"] for row in text.attempts] == ["too_short", "too_short"]


def test_review_empty_envelope_falls_through_to_next_rank(monkeypatch):
    install_rank_walk(monkeypatch)
    client = make_json_client({
        "free-primary-placeholder": '{"findings":[],"proposals":[]}',
        "free-fallback-placeholder": json.dumps(GOOD_REVIEW, ensure_ascii=False),
    })
    system, user = review_prompt()
    text = asyncio.run(client.complete(system=system, user=user))
    assert json.loads(text) == GOOD_REVIEW
    assert text.rank == 2
    assert [row["outcome"] for row in text.attempts] == ["too_short", "success"]


def test_tidy_empty_envelope_without_moments_stays_success(monkeypatch):
    install_rank_walk(monkeypatch)
    client = make_json_client({
        "free-primary-placeholder": '{"tag_proposals":[]}',
        "free-fallback-placeholder": json.dumps(GOOD_TIDY, ensure_ascii=False),
    })
    body = copy.deepcopy(TIDY_REQUEST)
    body["tidy"]["moments"] = []
    system, user = tidy_prompt(body)
    text = asyncio.run(client.complete(system=system, user=user))
    assert json.loads(text) == {"tag_proposals": []}
    assert text.rank == 1
    assert [row["outcome"] for row in text.attempts] == ["success"]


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


def make_service(result, *, search=None, ledger=None):
    fake = FakeComplete(result)
    model = LovetreeAssistantModel(
        fake, rank_source=fake, json_complete=fake, json_rank_source=fake,
        find_search=search,
    )
    return LovetreeAssistantService(
        model, ledger or InMemoryLovetreeLedger())


def test_tidy_filtered_drops_are_logged_without_content(caplog):
    overlong = "x" * 25
    raw = {
        "tag_proposals": [
            {"moment_id": "moment-foreign-sentinel", "tags": ["남의태그"]},
            {"moment_id": "moment-1",
             "tags": ["봄", overlong, "노래", "공연", "연습", "겨울", "바다"]},
        ],
    }
    with caplog.at_level(logging.WARNING):
        answer = asyncio.run(
            make_service(raw).assist(copy.deepcopy(TIDY_REQUEST)))
    assert answer["status"] == "partial"
    assert answer["tag_proposals"] == [
        {"moment_id": "moment-1", "tags": ["봄", "노래", "공연", "연습", "겨울"]},
    ]
    assert "mode=tree_tidy" in caplog.text
    assert "reason=filtered" in caplog.text
    assert "dropped=3" in caplog.text
    assert "moment-foreign-sentinel" not in caplog.text
    assert "남의태그" not in caplog.text


def test_review_filtered_log_has_reason_code(caplog):
    raw = {
        "findings": [],
        "proposals": [
            {"type": "tag_change", "moment_id": "moment-foreign-sentinel",
             "tags": ["남의태그"]},
        ],
    }
    with caplog.at_level(logging.WARNING):
        answer = asyncio.run(
            make_service(raw).assist(copy.deepcopy(REVIEW_REQUEST)))
    assert answer == {"status": "partial", "findings": [], "proposals": []}
    assert "mode=tree_review" in caplog.text
    assert "reason=filtered" in caplog.text
    assert "dropped=1" in caplog.text
    assert "moment-foreign-sentinel" not in caplog.text


class FakeSearchError(Exception):
    def __init__(self, message, *, status_code):
        super().__init__(message)
        self.status_code = status_code


class FakeSearch:
    def __init__(self, error):
        self.error = error
        self.calls = []

    async def __call__(self, query, limit=5):
        self.calls.append(query)
        raise self.error


class QueueComplete:
    def __init__(self, responses):
        self.responses = list(responses)
        self.last_rank = 1
        self.last_attempts = []

    async def __call__(self, *, system, user):
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return json.dumps(item, ensure_ascii=False)


def test_find_search_failed_logs_error_type_and_status_only(caplog):
    complete = QueueComplete([{"queries": ["검색어 sentinel-query"]}])
    search = FakeSearch(FakeSearchError("sentinel-boom", status_code=503))
    model = LovetreeAssistantModel(
        complete, json_complete=complete, rank_source=complete,
        find_search=search,
    )
    service = LovetreeAssistantService(model, InMemoryLovetreeLedger())
    with caplog.at_level(logging.WARNING):
        answer = asyncio.run(service.assist(copy.deepcopy(FIND_REQUEST)))
    assert answer == {"ok": False, "error": "find_unavailable"}
    assert "mode=find" in caplog.text
    assert "reason=search_failed" in caplog.text
    assert "error_type=FakeSearchError" in caplog.text
    assert "http_status=503" in caplog.text
    assert "sentinel-query" not in caplog.text
    assert "sentinel-boom" not in caplog.text


def test_find_and_review_ledger_rows_are_written_once_each(tmp_path):
    path = tmp_path / "assistant-empty.sqlite3"
    binding = SqliteLedger(path)
    binding.apply_migrations()

    async def failing_search(query, limit=5):
        raise FakeSearchError("down", status_code=502)

    find_complete = QueueComplete([{"queries": ["직캠"]}])
    find_model = LovetreeAssistantModel(
        find_complete, json_complete=find_complete,
        rank_source=find_complete, find_search=failing_search,
    )
    review_fake = FakeComplete(GOOD_REVIEW)
    review_model = LovetreeAssistantModel(
        review_fake, rank_source=review_fake,
        json_complete=review_fake, json_rank_source=review_fake,
    )
    ledger = D1LovetreeStore(binding)

    async def run_both():
        find_service = LovetreeAssistantService(find_model, ledger)
        review_service = LovetreeAssistantService(review_model, ledger)
        await find_service.assist(copy.deepcopy(FIND_REQUEST))
        await review_service.assist(copy.deepcopy(REVIEW_REQUEST))

    asyncio.run(run_both())
    rows = binding.connect().execute(
        "SELECT feature,status,char_count FROM lovetree_assistant_calls ORDER BY id"
    ).fetchall()
    assert [tuple(row) for row in rows] == [
        ("find", "unavailable", 0),
        ("tree_review", "ok", 0),
    ]
    binding.close()
