"""Lovetree harness step 2: ask can propose one tool call; lovetree executes it.

Providers are fake; no live network call. The route fake returns an answer
string carrying tool-call evidence the way the rank client does; the rank
client tests drive the formal free-rank client with a fake stream.
"""
from __future__ import annotations

import asyncio
import copy
import json

import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot import router_core, tier_fallback
from app.pilot.lovetree_assistant import (
    InMemoryLovetreeLedger,
    LovetreeAssistantModel,
    LovetreeAssistantService,
    LovetreeModelUnavailable,
    LovetreeRequestError,
    validate_lovetree_input,
)
from app.pilot.lovetree_assistant_runtime import FormalFreeLovetreeClient
from app.pilot.router_core import RouteDecision
from app.pilot.scout_draft_runtime import SCOUT_CLIENT_KEY_ENV
from app.pilot.stream_types import StreamEvent, StreamToolCall

FAKE_SECRET = "shared-client-only-fake-secret-never-a-real-key-0123456789"
USER_HASH = "b" * 64
AUTH = {"x-padiem-app-id": "lovetree", "x-padiem-app-key": FAKE_SECRET}
PATH = "/api/pilot/v1/tasks/lovetree_assistant"

TOOLS = [
    {
        "name": "tree_tidy",
        "description": "태그 없는 순간에 붙일 태그를 제안합니다.",
        "parameters": {
            "type": "object",
            "properties": {"scope": {"type": "string", "enum": ["tree", "collected"]}},
            "required": ["scope"],
            "additionalProperties": False,
        },
    },
    {
        "name": "find",
        "description": "말로 설명한 영상을 찾아 후보를 보여 줍니다.",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string", "minLength": 1, "maxLength": 300}},
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "tree_check",
        "description": "규칙으로 점검합니다.",
        "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
    },
]

GOOD_TEXT = "태그가 없는 순간부터 살펴볼까요? 제안에서 고른 태그만 저장할 수 있어요."
GOOD_JSON = json.dumps(
    {"text": GOOD_TEXT, "proposals": {}, "next_action": None}, ensure_ascii=False)


def ask_request(**extra):
    request = {
        "mode": "ask",
        "user_hash": USER_HASH,
        "question": "태그가 안 붙은 내 순간들 좀 정리해 볼까?",
        "history": [],
    }
    request.update(extra)
    return request


class FakeAnswer(str):
    """The rank client's answer shape: envelope text plus tool evidence."""


def _answer(*, tool_calls=(), tools_supported=True, text=GOOD_JSON):
    answer = FakeAnswer(text)
    answer.tool_calls = list(tool_calls)
    answer.tools_supported = tools_supported
    answer.rank = 1
    answer.attempts = []
    return answer


class FakeToolModel:
    def __init__(self, answer):
        self.answer = answer
        self.calls = []
        self.last_rank = 1
        self.last_attempts = []

    async def complete(self, *, system, user, tools=None, tool_schemas=None):
        self.calls.append({
            "system": system, "user": user, "tools": tools,
            "tool_schemas": tool_schemas})
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def make_client(monkeypatch, fake):
    monkeypatch.setenv(SCOUT_CLIENT_KEY_ENV, FAKE_SECRET)
    app = create_app()
    model = LovetreeAssistantModel(fake.complete, rank_source=fake)
    app.state.lovetree_assistant_service = LovetreeAssistantService(
        model, InMemoryLovetreeLedger(), daily_limit=20)
    return TestClient(app)


def _events(text):
    out = []
    for frame in text.split("\n\n"):
        if not frame.startswith("event: "):
            continue
        lines = frame.splitlines()
        out.append((lines[0][7:], json.loads(lines[1][6:])))
    return out


def _call(name, arguments):
    return {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)}


# --- route / service surface ---

def test_ask_with_tools_complete_carries_validated_tool_call(monkeypatch):
    fake = FakeToolModel(_answer(tool_calls=[_call("tree_tidy", {"scope": "tree"})]))
    client = make_client(monkeypatch, fake)
    res = client.post(PATH, json=ask_request(tools=copy.deepcopy(TOOLS)), headers=AUTH)
    assert res.status_code == 200
    complete = _events(res.text)[-1][1]
    assert complete["tool_call"] == {"name": "tree_tidy", "arguments": {"scope": "tree"}}
    assert complete["tools_supported"] is True
    assert complete["next_action"] is None
    # The facade hands the rank client the function-shaped declarations.
    sent = fake.calls[0]["tools"]
    assert [item["function"]["name"] for item in sent] == ["tree_tidy", "find", "tree_check"]


def test_ask_with_tools_json_format_carries_tool_call(monkeypatch):
    fake = FakeToolModel(_answer(tool_calls=[_call("find", {"query": "봄날 직캠"})]))
    client = make_client(monkeypatch, fake)
    body = client.post(
        f"{PATH}?format=json", json=ask_request(tools=copy.deepcopy(TOOLS)), headers=AUTH).json()
    assert body["tool_call"] == {"name": "find", "arguments": {"query": "봄날 직캠"}}
    assert body["tools_supported"] is True
    assert body["text"] == GOOD_TEXT


@pytest.mark.parametrize("bad_arguments", [
    {"scope": "elsewhere"},
    {},
    {"scope": "tree", "extra": 1},
    {"scope": 3},
])
def test_ask_with_tools_invalid_arguments_drop_the_call(monkeypatch, bad_arguments):
    fake = FakeToolModel(_answer(tool_calls=[_call("tree_tidy", bad_arguments)]))
    client = make_client(monkeypatch, fake)
    body = client.post(
        f"{PATH}?format=json", json=ask_request(tools=copy.deepcopy(TOOLS)), headers=AUTH).json()
    assert body["tool_call"] is None
    assert body["tools_supported"] is True
    assert body["text"] == GOOD_TEXT


def test_ask_with_tools_multiple_calls_drop_the_call(monkeypatch):
    fake = FakeToolModel(_answer(tool_calls=[
        _call("tree_tidy", {"scope": "tree"}), _call("tree_check", {})]))
    client = make_client(monkeypatch, fake)
    body = client.post(
        f"{PATH}?format=json", json=ask_request(tools=copy.deepcopy(TOOLS)), headers=AUTH).json()
    assert body["tool_call"] is None
    assert body["text"] == GOOD_TEXT


def test_ask_with_tools_undeclared_call_drops_the_call(monkeypatch):
    fake = FakeToolModel(_answer(tool_calls=[_call("not_declared", {})]))
    client = make_client(monkeypatch, fake)
    body = client.post(
        f"{PATH}?format=json", json=ask_request(tools=copy.deepcopy(TOOLS)), headers=AUTH).json()
    assert body["tool_call"] is None


def test_ask_answered_by_unsupported_rank_reports_not_supported(monkeypatch):
    fake = FakeToolModel(_answer(tool_calls=[], tools_supported=False))
    client = make_client(monkeypatch, fake)
    body = client.post(
        f"{PATH}?format=json", json=ask_request(tools=copy.deepcopy(TOOLS)), headers=AUTH).json()
    assert body["tools_supported"] is False
    assert body["tool_call"] is None
    assert body["text"] == GOOD_TEXT


def test_ask_without_tools_response_is_unchanged(monkeypatch):
    fake = FakeToolModel(_answer(tool_calls=[_call("tree_tidy", {"scope": "tree"})]))
    client = make_client(monkeypatch, fake)
    res = client.post(PATH, json=ask_request(), headers=AUTH)
    complete = _events(res.text)[-1][1]
    assert "tool_call" not in complete
    assert "tools_supported" not in complete
    body = client.post(f"{PATH}?format=json", json=ask_request(), headers=AUTH).json()
    assert set(body) == {"text", "status", "rank", "elapsed_ms", "proposals", "next_action"}


def test_ask_with_tools_unavailable_still_reports_not_supported(monkeypatch):
    fake = FakeToolModel(LovetreeModelUnavailable())
    client = make_client(monkeypatch, fake)
    body = client.post(
        f"{PATH}?format=json", json=ask_request(tools=copy.deepcopy(TOOLS)), headers=AUTH).json()
    assert body["status"] == "unavailable"
    assert body["tools_supported"] is False
    assert body["tool_call"] is None


# --- request validation ---

def test_ask_tools_over_the_limit_is_rejected():
    tools = [copy.deepcopy(TOOLS[2]) for _ in range(33)]
    for index, tool in enumerate(tools):
        tool["name"] = f"tool_{index}"
    with pytest.raises(LovetreeRequestError) as caught:
        validate_lovetree_input(ask_request(tools=tools))
    assert caught.value.field == "tools"
    assert caught.value.reason == "too_many"


@pytest.mark.parametrize("bad_tools", [
    [{"name": "bad name!", "description": "x", "parameters": {"type": "object", "properties": {}}}],
    [{"name": "ok_tool", "description": "x", "parameters": {"type": "object", "properties": {}}},
     {"name": "ok_tool", "description": "y", "parameters": {"type": "object", "properties": {}}}],
    [{"name": "ok_tool", "description": "x", "parameters": "nope"}],
    [{"description": "x", "parameters": {"type": "object", "properties": {}}}],
])
def test_ask_tools_malformed_is_rejected(bad_tools):
    with pytest.raises(LovetreeRequestError) as caught:
        validate_lovetree_input(ask_request(tools=bad_tools))
    assert caught.value.field == "tools"


def test_ask_tools_not_a_list_is_rejected():
    with pytest.raises(LovetreeRequestError) as caught:
        validate_lovetree_input(ask_request(tools={"name": "x"}))
    assert caught.value.field == "tools"
    assert caught.value.reason == "invalid_type"


def test_ask_tools_normalized_into_request():
    normalized = validate_lovetree_input(ask_request(tools=copy.deepcopy(TOOLS)))
    assert [tool["name"] for tool in normalized["tools"]] == ["tree_tidy", "find", "tree_check"]
    assert normalized["tools"][0]["parameters"]["properties"]["scope"]["enum"] == ["tree", "collected"]


# --- rank client surface ---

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


def _install_walk(monkeypatch, supported_ids):
    import app.pilot.tool_channel as tool_channel

    def fake_resolve(model_id, product_tier="free"):
        return _decision("rank-one", ["rank-two"])

    monkeypatch.setattr(router_core, "resolve_manual_route", fake_resolve)
    monkeypatch.setattr(tier_fallback, "effective_tier_default", lambda: "rank-one")
    monkeypatch.setattr(
        tool_channel, "model_supports_tools",
        lambda model_id: model_id in supported_ids)


def _stream(events):
    async def gen():
        for event in events:
            yield event

    return gen()


def _wrapped_tools():
    return [{
        "type": "function",
        "function": {
            "name": "tree_tidy",
            "description": "태그 제안",
            "parameters": {"type": "object", "properties": {"scope": {"type": "string"}}},
        },
    }]


def test_rank_client_sends_tools_and_captures_the_call(monkeypatch):
    _install_walk(monkeypatch, {"rank-one", "rank-two"})
    captured = []

    def fake_call(**kwargs):
        captured.append(kwargs)
        return _stream([
            StreamEvent(delta_content=GOOD_JSON),
            StreamEvent(tool_call=StreamToolCall(
                "call-1", "tree_tidy", '{"scope": "tree"}', 0)),
            StreamEvent(done=True),
        ])

    client = FormalFreeLovetreeClient(
        caller=fake_call, first_byte_seconds=1.0, attempt_seconds=5.0, budget_seconds=10.0)
    result = asyncio.run(client.complete(
        system="s", user=json.dumps({"mode": "ask"}), tools=_wrapped_tools()))
    assert captured[0]["tools"] == _wrapped_tools()
    assert result.tool_calls[0]["name"] == "tree_tidy"
    assert json.loads(result.tool_calls[0]["arguments"]) == {"scope": "tree"}
    assert result.tools_supported is True


def test_rank_client_falls_back_without_tools_when_rank_cannot_serve(monkeypatch):
    _install_walk(monkeypatch, {"rank-one"})

    class Boom(RuntimeError):
        pass

    captured = []

    def fake_call(**kwargs):
        captured.append(kwargs)
        if kwargs["model_id"] == "rank-one":
            raise Boom()
        return _stream([StreamEvent(delta_content=GOOD_JSON), StreamEvent(done=True)])

    client = FormalFreeLovetreeClient(
        caller=fake_call, first_byte_seconds=1.0, attempt_seconds=5.0, budget_seconds=10.0)
    result = asyncio.run(client.complete(
        system="s", user=json.dumps({"mode": "ask"}), tools=_wrapped_tools()))
    assert captured[0]["tools"] == _wrapped_tools()
    assert "tools" not in captured[1]
    assert result.tools_supported is False
    assert result.tool_calls == []


TOOL_SCHEMAS = {
    "tree_tidy": {
        "type": "object",
        "properties": {"scope": {"type": "string", "enum": ["tree", "collected"]}},
        "required": ["scope"],
        "additionalProperties": False,
    },
}


def _call_only_stream(name, arguments):
    return _stream([
        StreamEvent(tool_call=StreamToolCall("call-1", name, arguments, 0)),
        StreamEvent(done=True),
    ])


def test_rank_client_call_only_valid_succeeds_without_next_rank(monkeypatch):
    _install_walk(monkeypatch, {"rank-one", "rank-two"})
    captured = []

    def fake_call(**kwargs):
        captured.append(kwargs)
        return _call_only_stream("tree_tidy", '{"scope": "tree"}')

    client = FormalFreeLovetreeClient(
        caller=fake_call, first_byte_seconds=1.0, attempt_seconds=5.0, budget_seconds=10.0)
    result = asyncio.run(client.complete(
        system="s", user=json.dumps({"mode": "ask"}),
        tools=_wrapped_tools(), tool_schemas=TOOL_SCHEMAS))
    assert str(result) == ""
    assert result.rank == 1
    assert len(captured) == 1
    assert result.tool_calls[0]["name"] == "tree_tidy"
    assert result.tools_supported is True


def test_rank_client_call_only_invalid_falls_to_next_rank(monkeypatch):
    _install_walk(monkeypatch, {"rank-one", "rank-two"})
    captured = []

    def fake_call(**kwargs):
        captured.append(kwargs)
        if kwargs["model_id"] == "rank-one":
            return _call_only_stream("tree_tidy", '{"scope": "elsewhere"}')
        return _stream([StreamEvent(delta_content=GOOD_JSON), StreamEvent(done=True)])

    client = FormalFreeLovetreeClient(
        caller=fake_call, first_byte_seconds=1.0, attempt_seconds=5.0, budget_seconds=10.0)
    result = asyncio.run(client.complete(
        system="s", user=json.dumps({"mode": "ask"}),
        tools=_wrapped_tools(), tool_schemas=TOOL_SCHEMAS))
    assert [call["model_id"] for call in captured] == ["rank-one", "rank-two"]
    assert result.rank == 2
    assert result.tool_calls == []
    assert result.tools_supported is True


def test_rank_client_call_only_without_tools_still_empty(monkeypatch):
    _install_walk(monkeypatch, {"rank-one", "rank-two"})
    captured = []

    def fake_call(**kwargs):
        captured.append(kwargs)
        if kwargs["model_id"] == "rank-one":
            return _call_only_stream("tree_tidy", '{"scope": "tree"}')
        return _stream([StreamEvent(delta_content=GOOD_JSON), StreamEvent(done=True)])

    client = FormalFreeLovetreeClient(
        caller=fake_call, first_byte_seconds=1.0, attempt_seconds=5.0, budget_seconds=10.0)
    result = asyncio.run(client.complete(
        system="s", user=json.dumps({"mode": "ask"})))
    assert [call["model_id"] for call in captured] == ["rank-one", "rank-two"]
    assert "tools" not in captured[0]
    assert result.rank == 2


# --- call-only success at the facade ---

def test_ask_call_only_valid_succeeds_with_empty_text(monkeypatch):
    fake = FakeToolModel(_answer(
        text="", tool_calls=[_call("tree_tidy", {"scope": "tree"})]))
    client = make_client(monkeypatch, fake)
    body = client.post(
        f"{PATH}?format=json", json=ask_request(tools=copy.deepcopy(TOOLS)), headers=AUTH).json()
    assert body["status"] == "ok"
    assert body["text"] == ""
    assert body["tool_call"] == {"name": "tree_tidy", "arguments": {"scope": "tree"}}
    assert body["tools_supported"] is True
    res = client.post(PATH, json=ask_request(tools=copy.deepcopy(TOOLS)), headers=AUTH)
    events = _events(res.text)
    assert [name for name, _payload in events] == ["complete"]
    assert events[0][1]["tool_call"] == {"name": "tree_tidy", "arguments": {"scope": "tree"}}
    assert events[0][1]["tools_supported"] is True


def test_ask_call_only_invalid_stays_unavailable_at_facade(monkeypatch):
    fake = FakeToolModel(_answer(
        text="", tool_calls=[_call("tree_tidy", {"scope": "elsewhere"})]))
    client = make_client(monkeypatch, fake)
    body = client.post(
        f"{PATH}?format=json", json=ask_request(tools=copy.deepcopy(TOOLS)), headers=AUTH).json()
    assert body["status"] == "unavailable"
    assert body["tool_call"] is None
    assert body["tools_supported"] is False
