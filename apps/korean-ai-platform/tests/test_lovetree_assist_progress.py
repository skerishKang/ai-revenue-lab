"""Lovetree #2709: ask progress events and partial answers."""
from __future__ import annotations

import asyncio
import copy
import json

from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot import router_core, tier_fallback
from app.pilot.lovetree_assistant import (
    InMemoryLovetreeLedger,
    LovetreeAssistantModel,
    LovetreeAssistantService,
)
from app.pilot.lovetree_assistant_runtime import FormalFreeLovetreeClient
from app.pilot.router_core import RouteDecision
from app.pilot.scout_draft_runtime import SCOUT_CLIENT_KEY_ENV
from app.pilot.stream_types import StreamEvent, StreamToolCall, StreamUsage

FAKE_SECRET = "shared-client-only-fake-secret-never-a-real-key-0123456789"
AUTH = {"x-padiem-app-id": "lovetree", "x-padiem-app-key": FAKE_SECRET}
PATH = "/api/pilot/v1/tasks/lovetree_assistant"
USER_HASH = "d" * 64
SCREEN = {
    "screen": "explore",
    "view": "trees.shelf",
    "filters": [],
    "items": [
        {"type": "tree", "id": "t1", "title": "봄 공연", "tags": ["설렘"], "count": 2},
        {"type": "tree", "id": "t2", "title": "여름 연습", "tags": ["뿌듯함"], "count": 1},
    ],
    "total": 2,
    "truncated": False,
}
BASE = {
    "mode": "ask",
    "user_hash": USER_HASH,
    "question": "지금 화면에 있는 트리들 설명해줘",
    "history": [],
}
NEW_REQUEST = {**BASE, "profile": "lovetree.assist", "screen_context": SCREEN}
GOOD_TEXT = "공개 트리가 두 개 보여요. 어느 쪽부터 더 볼까요?"
GOOD = {"text": GOOD_TEXT, "proposals": {}, "next_action": None}
GOOD_JSON = json.dumps(GOOD, ensure_ascii=False)
TOOLS = [{
    "name": "tree_tidy",
    "description": "태그 없는 순간에 붙일 태그를 제안합니다.",
    "parameters": {
        "type": "object",
        "properties": {"scope": {"type": "string", "enum": ["tree", "collected"]}},
        "required": ["scope"],
        "additionalProperties": False,
    },
}]


def decision():
    return RouteDecision(
        route_mode="manual",
        selected_provider="fake-provider",
        selected_model="rank-one",
        selected_upstream_model="up-rank-one",
        selected_route_id="platform:rank-one",
        reason_codes=["manual_selection"],
        fallback_allowed=True,
        eligible_fallback=[{
            "model_id": "rank-two",
            "upstream_model": "up-rank-two",
            "provider": "fake-provider",
            "platform_provider_id": "fake-provider",
            "route_id": "platform:rank-two",
            "reason": "owner_selected_tier_fallback",
        }],
        excluded_candidates=[],
        credential_available=True,
        credential_status="key_available",
        evidence_status="resolved_not_called",
        request_id="b14req_fake",
        provider_mode="live",
        credential_source="platform_secret",
        platform_provider_id="fake-provider",
    )


def install_walk(monkeypatch, supported_ids=()):
    monkeypatch.setattr(router_core, "resolve_manual_route",
                        lambda model_id, product_tier="free": decision())
    monkeypatch.setattr(tier_fallback, "effective_tier_default",
                        lambda: "rank-one")
    if supported_ids:
        import app.pilot.tool_channel as tool_channel
        monkeypatch.setattr(tool_channel, "model_supports_tools",
                            lambda model_id: model_id in supported_ids)


def stream(main_text, *, finish_reason="stop", tool_calls=()):
    text = json.dumps(main_text, ensure_ascii=False) if isinstance(main_text, dict) else main_text

    async def gen():
        midpoint = max(1, len(text) // 2)
        yield StreamEvent(delta_content=text[:midpoint])
        yield StreamEvent(delta_content=text[midpoint:])
        for call in tool_calls:
            yield StreamEvent(tool_call=call)
        yield StreamEvent(
            finish_reason=finish_reason,
            usage=StreamUsage(completion_tokens=80),
        )
        yield StreamEvent(done=True)

    return gen()


def make_client(monkeypatch, fake_call, *, supported_ids=(), first_byte=0.5,
                attempt=1.0, budget=3.0):
    monkeypatch.setenv(SCOUT_CLIENT_KEY_ENV, FAKE_SECRET)
    install_walk(monkeypatch, supported_ids)
    client_model = FormalFreeLovetreeClient(
        caller=fake_call,
        first_byte_seconds=first_byte,
        attempt_seconds=attempt,
        budget_seconds=budget,
    )
    model = LovetreeAssistantModel(client_model.complete, rank_source=client_model)
    app = create_app()
    app.state.lovetree_assistant_service = LovetreeAssistantService(
        model, InMemoryLovetreeLedger(), daily_limit=20)
    return TestClient(app)


def events(text):
    out = []
    for frame in text.split("\n\n"):
        lines = frame.splitlines()
        if not lines or lines[0].startswith(":"):
            continue
        name = next(line[7:] for line in lines if line.startswith("event: "))
        data = next(line[6:] for line in lines if line.startswith("data: "))
        out.append((name, json.loads(data)))
    return out


def progress(ev):
    return [payload for name, payload in ev if name == "progress"]


def deltas(ev):
    return "".join(payload["delta"] for name, payload in ev if name == "delta")


def test_ask_progress_order_and_timeout_fallback_without_model_names(monkeypatch, caplog):
    calls = []

    def fake_call(**kwargs):
        calls.append(kwargs["model_id"])
        if kwargs["model_id"] == "rank-one":
            async def stalled():
                await asyncio.sleep(5)
                if False:
                    yield StreamEvent(done=True)
            return stalled()
        return stream(GOOD)

    client = make_client(monkeypatch, fake_call, first_byte=0.03, attempt=0.05, budget=2.0)
    response = client.post(PATH, json=copy.deepcopy(NEW_REQUEST), headers=AUTH)
    assert response.status_code == 200
    ev = events(response.text)
    assert progress(ev) == [
        {"stage": "accepted"},
        {"stage": "model_started", "rank": 1},
        {"stage": "rank_fallback", "reason": "timeout"},
        {"stage": "model_started", "rank": 2},
    ]
    assert calls == ["rank-one", "rank-two"]
    assert deltas(ev) == GOOD_TEXT
    complete = ev[-1][1]
    assert ev[-1][0] == "complete"
    assert complete["status"] == "ok"
    assert complete["rank"] == 2
    for secret in ("rank-one", "rank-two", "up-rank-one", "fake-provider"):
        assert secret not in response.text
        assert secret not in caplog.text


def test_ask_rank_fallback_reason_error_on_provider_error(monkeypatch):
    calls = []

    class Boom(RuntimeError):
        pass

    def fake_call(**kwargs):
        calls.append(kwargs["model_id"])
        if kwargs["model_id"] == "rank-one":
            raise Boom()
        return stream(GOOD)

    client = make_client(monkeypatch, fake_call)
    response = client.post(PATH, json=copy.deepcopy(NEW_REQUEST), headers=AUTH)
    ev = events(response.text)
    assert progress(ev) == [
        {"stage": "accepted"},
        {"stage": "model_started", "rank": 1},
        {"stage": "rank_fallback", "reason": "error"},
        {"stage": "model_started", "rank": 2},
    ]
    assert calls == ["rank-one", "rank-two"]
    assert ev[-1][1]["status"] == "ok"
    assert ev[-1][1]["rank"] == 2


def test_ask_progress_tool_selected_before_deltas_and_complete(monkeypatch):
    def fake_call(**kwargs):
        return stream(
            GOOD, tool_calls=[StreamToolCall(
                "call-1", "tree_tidy", '{"scope": "tree"}', 0)])

    client = make_client(monkeypatch, fake_call, supported_ids={"rank-one"})
    response = client.post(
        PATH, json={**copy.deepcopy(NEW_REQUEST), "tools": copy.deepcopy(TOOLS)}, headers=AUTH)
    ev = events(response.text)
    assert progress(ev) == [
        {"stage": "accepted"},
        {"stage": "model_started", "rank": 1},
        {"stage": "tool_selected"},
    ]
    assert ev[-1][0] == "complete"
    assert ev[-1][1]["tool_call"] == {"name": "tree_tidy", "arguments": {"scope": "tree"}}
    assert ev[-1][1]["tools_supported"] is True
    assert deltas(ev) == GOOD_TEXT


def test_ask_first_content_then_timeout_is_partial_without_fallback(monkeypatch):
    calls = []

    def fake_call(**kwargs):
        calls.append(kwargs["model_id"])
        async def cut():
            yield StreamEvent(delta_content='{"text":"받은 데까지예요.')
            await asyncio.sleep(5)
            if False:
                yield StreamEvent(done=True)
        return cut()

    client = make_client(monkeypatch, fake_call, first_byte=0.5, attempt=0.04, budget=2.0)
    response = client.post(PATH, json=copy.deepcopy(NEW_REQUEST), headers=AUTH)
    ev = events(response.text)
    assert calls == ["rank-one"]
    assert progress(ev) == [
        {"stage": "accepted"},
        {"stage": "model_started", "rank": 1},
    ]
    assert deltas(ev) == "받은 데까지예요."
    complete = ev[-1][1]
    assert ev[-1][0] == "complete"
    assert complete["status"] == "partial"
    assert complete["end_reason"] == "timeout"
    assert complete["timeout_kind"] == "attempt_total"
    assert complete["rank"] == 1
    assert "tool_call" not in complete


def test_ask_first_content_then_provider_error_is_partial_error(monkeypatch):
    calls = []

    class Boom(RuntimeError):
        pass

    def fake_call(**kwargs):
        calls.append(kwargs["model_id"])
        async def broken():
            yield StreamEvent(delta_content='{"text":"끊긴 답')
            raise Boom()
        return broken()

    client = make_client(monkeypatch, fake_call)
    response = client.post(PATH, json=copy.deepcopy(NEW_REQUEST), headers=AUTH)
    ev = events(response.text)
    assert calls == ["rank-one"]
    assert progress(ev) == [
        {"stage": "accepted"},
        {"stage": "model_started", "rank": 1},
    ]
    assert deltas(ev) == "끊긴 답"
    complete = ev[-1][1]
    assert complete["status"] == "partial"
    assert complete["end_reason"] == "error"
    assert "timeout_kind" not in complete


def test_ask_finish_reason_length_is_partial_length(monkeypatch):
    calls = []

    def fake_call(**kwargs):
        calls.append(kwargs["model_id"])
        async def cut():
            yield StreamEvent(delta_content='{"text":"길이에 걸린 답","proposals":{}')
            yield StreamEvent(finish_reason="length")
            yield StreamEvent(done=True)
        return cut()

    client = make_client(monkeypatch, fake_call)
    response = client.post(PATH, json=copy.deepcopy(NEW_REQUEST), headers=AUTH)
    ev = events(response.text)
    assert calls == ["rank-one"]
    assert deltas(ev) == "길이에 걸린 답"
    complete = ev[-1][1]
    assert complete["status"] == "partial"
    assert complete["end_reason"] == "length"
    assert "timeout_kind" not in complete


def test_legacy_ask_without_screen_context_has_no_progress_and_keeps_fallback(monkeypatch):
    calls = []

    def fake_call(**kwargs):
        calls.append(kwargs["model_id"])
        if kwargs["model_id"] == "rank-one":
            async def cut():
                yield StreamEvent(delta_content='{"text":"옛 첫 시도')
                await asyncio.sleep(5)
                if False:
                    yield StreamEvent(done=True)
            return cut()
        return stream(GOOD)

    client = make_client(monkeypatch, fake_call, first_byte=0.5, attempt=0.04, budget=2.0)
    response = client.post(PATH, json={**BASE, "item": {
        "type": "tree", "id": "t1", "title": "나무", "text": "화면 글"}}, headers=AUTH)
    ev = events(response.text)
    assert calls == ["rank-one", "rank-two"]
    assert [name for name, _ in ev if name == "progress"] == []
    assert deltas(ev) == GOOD_TEXT
    complete = ev[-1][1]
    assert complete["status"] == "ok"
    assert complete["rank"] == 2
    assert set(complete) == {"status", "rank", "elapsed_ms", "proposals", "next_action"}
