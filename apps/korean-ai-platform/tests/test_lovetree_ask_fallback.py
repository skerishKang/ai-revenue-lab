"""Lovetree ask 대체 순서 지연·빈 답 수정. 공급자는 전부 가짜다."""
from __future__ import annotations

import asyncio
import copy
import json
import re
import time

import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot import lovetree_assistant as contract
from app.pilot import tier_fallback
from app.pilot.lovetree_assistant import (
    InMemoryLovetreeLedger,
    LovetreeAssistantModel,
    LovetreeAssistantService,
)
from app.pilot.lovetree_assistant_runtime import FormalFreeLovetreeClient
from app.pilot.router_core import RouteDecision
from app.pilot.scout_draft_runtime import SCOUT_CLIENT_KEY_ENV
from app.pilot.stream_types import StreamEvent, StreamUsage

FAKE_SECRET = "shared-client-only-fake-secret-never-a-real-key-0123456789"
AUTH = {"x-padiem-app-id": "lovetree", "x-padiem-app-key": FAKE_SECRET}
PATH = "/api/pilot/v1/tasks/lovetree_assistant"
USER_HASH = "c" * 64

GOOD = {
    "text": "영상의 분위기를 살려 제목을 짧게 다듬었어요. 기존 태그와 어울리는 표현을 골랐어요. 메모에는 이번 장면의 감정을 남겼어요.",
    "proposals": {},
}
TINY = {"text": "네", "proposals": {}}
EMPTY_TEXT = {"text": "   ", "proposals": {}}

ASK_REQUEST = {
    "mode": "ask",
    "user_hash": USER_HASH,
    "item": {"type": "tree", "id": "tree-known", "title": "시험 트리", "text": "화면 글"},
    "question": "이 트리를 어떻게 소개할까요?",
    "history": [],
}

ASK_USER = json.dumps(
    {"mode": "ask", "question": "이 트리를 어떻게 소개하면 좋을까요?"},
    ensure_ascii=False,
)
TINY_QUESTION_USER = json.dumps({"mode": "ask", "question": "응"}, ensure_ascii=False)


class Upstream402(Exception):
    status_code = 402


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
        tier_fallback, "effective_tier_default", lambda: "free-primary-placeholder")


def _stream(payload, *, finish_reason="stop", completion_tokens=120):
    text = json.dumps(payload, ensure_ascii=False)

    async def gen():
        midpoint = max(1, len(text) // 2)
        yield StreamEvent(delta_content=text[:midpoint])
        yield StreamEvent(delta_content=text[midpoint:])
        # done 이벤트는 usage를 실을 수 없어 메타데이터는 앞 사건에 싣는다.
        yield StreamEvent(
            finish_reason=finish_reason,
            usage=StreamUsage(completion_tokens=completion_tokens),
        )
        yield StreamEvent(done=True)

    return gen()


def _rank_client(monkeypatch, primary_behavior, *, payment_skip_seconds=60.0):
    install_rank_walk(monkeypatch)
    calls = []

    def fake_call(**kwargs):
        model_id = kwargs["model_id"]
        calls.append(model_id)
        if model_id == "free-primary-placeholder":
            return primary_behavior()
        return _stream(GOOD)

    client = FormalFreeLovetreeClient(
        caller=fake_call,
        first_byte_seconds=1.0,
        attempt_seconds=5.0,
        budget_seconds=10.0,
        payment_skip_seconds=payment_skip_seconds,
    )
    return client, calls


def test_payment_required_rank_is_skipped_on_later_requests(monkeypatch):
    def primary():
        raise Upstream402()

    client, calls = _rank_client(monkeypatch, primary)

    async def run():
        first = await client.complete(system="s", user=ASK_USER)
        second = await client.complete(system="s", user=ASK_USER)
        return first, second

    first, second = asyncio.run(run())
    assert json.loads(first)["text"] == GOOD["text"]
    assert json.loads(second)["text"] == GOOD["text"]
    assert calls == [
        "free-primary-placeholder", "free-fallback-placeholder",
        "free-fallback-placeholder",
    ]
    assert client.last_rank == 2
    assert client.last_attempts[0]["outcome"] == "skipped_payment"


def test_payment_skip_expires(monkeypatch):
    def primary():
        raise Upstream402()

    client, calls = _rank_client(monkeypatch, primary, payment_skip_seconds=0.05)

    async def run():
        await client.complete(system="s", user=ASK_USER)
        await asyncio.sleep(0.07)
        await client.complete(system="s", user=ASK_USER)

    asyncio.run(run())
    assert calls == [
        "free-primary-placeholder", "free-fallback-placeholder",
        "free-primary-placeholder", "free-fallback-placeholder",
    ]


def test_stop_with_trivially_short_text_fails_over_to_next_rank(monkeypatch):
    client, calls = _rank_client(
        monkeypatch, lambda: _stream(TINY, completion_tokens=7))

    async def run():
        return await client.complete(system="s", user=ASK_USER)

    result = asyncio.run(run())
    assert json.loads(result)["text"] == GOOD["text"]
    assert client.last_rank == 2
    assert client.last_attempts[0]["outcome"] == "too_short"
    assert client.last_attempts[0]["completion_tokens"] == 7
    assert calls == ["free-primary-placeholder", "free-fallback-placeholder"]


def test_stop_with_empty_text_fails_over_to_next_rank(monkeypatch):
    client, calls = _rank_client(
        monkeypatch, lambda: _stream(EMPTY_TEXT, completion_tokens=7))

    async def run():
        return await client.complete(system="s", user=ASK_USER)

    result = asyncio.run(run())
    assert json.loads(result)["text"] == GOOD["text"]
    assert client.last_rank == 2
    assert client.last_attempts[0]["outcome"] == "bad_json"
    assert calls == ["free-primary-placeholder", "free-fallback-placeholder"]


def test_tiny_question_may_receive_tiny_answer(monkeypatch):
    client, calls = _rank_client(
        monkeypatch, lambda: _stream(TINY, completion_tokens=7))

    async def run():
        return await client.complete(system="s", user=TINY_QUESTION_USER)

    result = asyncio.run(run())
    assert json.loads(result)["text"] == "네"
    assert client.last_rank == 1
    assert calls == ["free-primary-placeholder"]


def make_client(monkeypatch):
    monkeypatch.setenv(SCOUT_CLIENT_KEY_ENV, FAKE_SECRET)
    install_rank_walk(monkeypatch)

    def fake_call(**kwargs):
        return _stream(GOOD)

    client_model = FormalFreeLovetreeClient(
        caller=fake_call, first_byte_seconds=1.0,
        attempt_seconds=5.0, budget_seconds=10.0,
    )
    model = LovetreeAssistantModel(client_model.complete, rank_source=client_model)
    app = create_app()
    app.state.lovetree_assistant_service = LovetreeAssistantService(
        model, InMemoryLovetreeLedger(), daily_limit=20)
    return TestClient(app)


def test_json_response_server_timing_header(monkeypatch):
    client = make_client(monkeypatch)
    res = client.post(f"{PATH}?format=json", json=copy.deepcopy(ASK_REQUEST), headers=AUTH)
    assert res.status_code == 200
    header = res.headers["server-timing"]
    assert re.search(r"(^|, )wait;dur=\d+", header)
    assert re.search(r"first-token;dur=\d+", header)
    assert re.search(r"total;dur=\d+", header)
    assert 'rank;desc="1"' in header
    assert set(res.json()) == {"text", "status", "rank", "elapsed_ms", "proposals", "next_action"}
    assert res.json()["next_action"] is None
    # 모델·공급자 이름은 머리에 없다.
    assert "free-primary-placeholder" not in header
    assert "fake-provider" not in header


def test_sse_response_header_and_complete_shape(monkeypatch):
    client = make_client(monkeypatch)
    res = client.post(PATH, json=copy.deepcopy(ASK_REQUEST), headers=AUTH)
    assert res.status_code == 200
    header = res.headers["server-timing"]
    # 스트림 머리는 시작 시점에 보낼 수 있는 대기 항목만 싣는다.
    assert re.fullmatch(r"wait;dur=\d+", header)
    complete = None
    for frame in res.text.split("\n\n"):
        if frame.startswith("event: complete"):
            complete = json.loads(frame.split("data: ", 1)[1])
    assert complete is not None
    assert set(complete) == {"status", "rank", "elapsed_ms", "proposals", "next_action"}
    assert complete["next_action"] is None
    assert complete["rank"] == 1
    assert "fake-provider" not in json.dumps(complete)
