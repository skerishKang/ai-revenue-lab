"""#9938 stage 1: the generic one-shot task window. Providers are fake."""
from __future__ import annotations

import asyncio
import copy
import json

import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot import router_core, tier_fallback
from app.pilot.generic_task import (
    GenericFormatFailure,
    GenericModel,
    GenericModelUnavailable,
    GenericService,
    InMemoryGenericLedger,
    RankedGenericText,
)
from app.pilot.generic_task_runtime import (
    GENERIC_APP_ID_ENV,
    GENERIC_BODY_MAX_BYTES_ENV,
    GENERIC_CLIENT_KEY_ENV,
    FormalFreeGenericTaskClient,
)
from app.pilot.reasoning_policy import REASONING_LEVELS
from app.pilot.router_core import RouteDecision
from app.pilot.stream_types import StreamEvent, StreamToolCall
from app.pilot import tool_channel
from app.pilot.conversation_policy import WireDepth

FAKE_SECRET = "generic-fake-secret-never-a-real-key-0123456789"
FAKE_APP_ID = "test-app"
USER_HASH = "a" * 64
AUTH = {"x-padiem-app-id": FAKE_APP_ID, "x-padiem-app-key": FAKE_SECRET}
PATH = "/api/pilot/v1/tasks/generic"

SCHEMA = {
    "type": "object",
    "properties": {"scope": {"type": "string", "enum": ["tree", "collected"]}},
    "required": ["scope"],
    "additionalProperties": False,
}


def generic_request(**extra):
    request = {
        "system": "제품 지시문입니다.",
        "messages": [{"role": "user", "content": "질문 본문입니다."}],
        "user_hash": USER_HASH,
        "user_tier": "free",
    }
    request.update(extra)
    return request


class FakeComplete:
    def __init__(self, result):
        self.result = result
        self.calls = []
        self.last_rank = 1
        self.last_attempts = [{"rank": 1, "outcome": "success"}]

    async def complete(self, *, system, messages, first_content_seconds=None,
                       reasoning_effort=None, response_schema=None):
        self.calls.append({
            "system": system, "messages": messages,
            "first_content_seconds": first_content_seconds,
            "reasoning_effort": reasoning_effort,
            "response_schema": response_schema,
        })
        if isinstance(self.result, Exception):
            raise self.result
        text = self.result if isinstance(self.result, str) else json.dumps(
            self.result, ensure_ascii=False)
        return RankedGenericText(text, rank=1, attempts=self.last_attempts)


def make_client(monkeypatch, fake, ledger=None, *, daily_limit=2000):
    monkeypatch.setenv(GENERIC_CLIENT_KEY_ENV, FAKE_SECRET)
    monkeypatch.setenv(GENERIC_APP_ID_ENV, FAKE_APP_ID)
    monkeypatch.delenv(GENERIC_BODY_MAX_BYTES_ENV, raising=False)
    app = create_app()
    ledger = ledger or InMemoryGenericLedger()
    model = GenericModel(fake.complete, rank_source=fake)
    app.state.generic_task_service = GenericService(
        model, ledger, daily_limit=daily_limit)
    return TestClient(app), ledger


def post(client, body=None, *, headers=AUTH):
    return client.post(PATH, json=body or generic_request(), headers=headers)


# --- route surface ---

def test_normal_call_returns_text_and_attempt_id(monkeypatch):
    fake = FakeComplete("모델의 답")
    client, ledger = make_client(monkeypatch, fake)
    res = post(client)
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["text"] == "모델의 답"
    assert body["attempt_id"] == 1
    assert ledger.rows[0]["id"] == 1
    assert set(ledger.rows[0]) == {
        "id", "app_id", "status", "rank", "elapsed_ms", "tier",
        "request_chars", "response_chars",
    }


def test_no_app_key_is_401(monkeypatch):
    fake = FakeComplete("답")
    client, _ledger = make_client(monkeypatch, fake)
    assert post(client, headers={}).status_code == 401
    wrong = {"x-padiem-app-id": FAKE_APP_ID, "x-padiem-app-key": "nope"}
    assert post(client, headers=wrong).status_code == 401
    assert fake.calls == []


def test_unconfigured_key_is_503(monkeypatch):
    monkeypatch.delenv(GENERIC_CLIENT_KEY_ENV, raising=False)
    monkeypatch.delenv(GENERIC_APP_ID_ENV, raising=False)
    app = create_app()
    res = TestClient(app).post(PATH, json=generic_request(), headers=AUTH)
    assert res.status_code == 503


def test_format_failure_and_model_failure_have_distinct_codes(monkeypatch):
    fake = FakeComplete(GenericFormatFailure())
    client, _ledger = make_client(monkeypatch, fake)
    res = post(client, generic_request(response_schema=copy.deepcopy(SCHEMA)))
    assert res.status_code == 422
    assert res.json()["error"]["code"] == "generic_response_format_failed"
    assert res.json()["attempt_id"] == 1

    fake2 = FakeComplete(GenericModelUnavailable())
    client2, _ledger2 = make_client(monkeypatch, fake2)
    res2 = post(client2, generic_request(response_schema=copy.deepcopy(SCHEMA)))
    assert res2.status_code == 502
    assert res2.json()["error"]["code"] == "generic_model_unavailable"


def test_input_error_is_400_with_details(monkeypatch):
    fake = FakeComplete("답")
    client, _ledger = make_client(monkeypatch, fake)
    res = post(client, generic_request(user_hash="user-123"))
    assert res.status_code == 400
    body = res.json()
    assert body["error"]["code"] == "generic_request_invalid"
    assert {"field": "user_hash", "reason": "invalid_value"} in body["error"]["details"]
    assert fake.calls == []


def test_private_field_in_messages_is_rejected(monkeypatch):
    fake = FakeComplete("답")
    client, _ledger = make_client(monkeypatch, fake)
    body = generic_request(messages=[
        {"role": "user", "content": "hi", "email": "x@example.invalid"}])
    res = post(client, body)
    assert res.status_code == 400
    assert fake.calls == []


@pytest.mark.parametrize("bad_first", [999, 30001])
def test_first_content_ms_out_of_range_is_400(monkeypatch, bad_first):
    fake = FakeComplete("답")
    client, _ledger = make_client(monkeypatch, fake)
    res = post(client, generic_request(first_content_ms=bad_first))
    assert res.status_code == 400
    assert fake.calls == []


def test_first_content_ms_wrong_type_is_400(monkeypatch):
    fake = FakeComplete("답")
    client, _ledger = make_client(monkeypatch, fake)
    res = post(client, generic_request(first_content_ms="fast"))
    assert res.status_code == 400
    assert fake.calls == []


def test_first_content_ms_in_range_reaches_the_client(monkeypatch):
    fake = FakeComplete("답")
    client, _ledger = make_client(monkeypatch, fake)
    res = post(client, generic_request(first_content_ms=20000))
    assert res.status_code == 200
    assert fake.calls[0]["first_content_seconds"] == 20.0


def test_reasoning_effort_validation_and_forwarding(monkeypatch):
    fake = FakeComplete("답")
    client, _ledger = make_client(monkeypatch, fake)
    bad = post(client, generic_request(reasoning_effort="deepest"))
    assert bad.status_code == 400
    assert fake.calls == []
    good = post(client, generic_request(reasoning_effort="low"))
    assert good.status_code == 200
    assert fake.calls[0]["reasoning_effort"] == "low"
    assert "low" in REASONING_LEVELS


def test_body_over_default_cap_is_400(monkeypatch):
    fake = FakeComplete("답")
    client, _ledger = make_client(monkeypatch, fake)
    big = generic_request(messages=[{"role": "user", "content": "x" * 70000}])
    res = post(client, big)
    assert res.status_code == 400
    assert {"field": "body", "reason": "too_large"} in res.json()["error"]["details"]
    assert fake.calls == []


def test_body_cap_raised_only_by_app_key_setting(monkeypatch):
    fake = FakeComplete("답")
    client, _ledger = make_client(monkeypatch, fake)
    monkeypatch.setenv(GENERIC_BODY_MAX_BYTES_ENV, "262144")
    big = generic_request(messages=[{"role": "user", "content": "x" * 100000}])
    assert post(client, big).status_code == 200


def test_body_cap_setting_is_clamped_to_the_maximum(monkeypatch):
    fake = FakeComplete("답")
    client, _ledger = make_client(monkeypatch, fake)
    monkeypatch.setenv(GENERIC_BODY_MAX_BYTES_ENV, "999999999")
    big = generic_request(messages=[{"role": "user", "content": "x" * 300000}])
    assert post(client, big).status_code == 400


def test_daily_limit_reports_limited(monkeypatch):
    fake = FakeComplete("답")
    client, _ledger = make_client(monkeypatch, fake, daily_limit=1)
    assert post(client).json()["status"] == "ok"
    second = post(client)
    assert second.status_code == 200
    assert second.json()["status"] == "limited"


def test_attempt_ids_increase_per_call(monkeypatch):
    fake = FakeComplete("답")
    client, ledger = make_client(monkeypatch, fake)
    assert post(client).json()["attempt_id"] == 1
    assert post(client).json()["attempt_id"] == 2
    assert [row["id"] for row in ledger.rows] == [1, 2]


def test_translate_content_through_generic_window_same_shape(monkeypatch):
    from app.pilot.translate import (
        InMemoryTranslateLedger, TranslateModel, TranslateService,
        render_translate_prompt, validate_translate_input,
    )
    from app.pilot.translate_runtime import SCOUT_CLIENT_KEY_ENV
    from app.pilot.scout_draft_runtime import SCOUT_CLIENT_KEY_ENV as _KEY

    good = {"translated_text": "Hello. A small spring performance.", "detected_lang": "ko"}
    reply = json.dumps(good, ensure_ascii=False)

    class ReplyFake:
        last_rank = 1
        last_attempts = []

        async def complete(self, *, system, user):
            return reply

    class GenericReplyFake:
        last_rank = 1
        last_attempts = []

        async def complete(self, *, system, messages, **_kw):
            return RankedGenericText(reply, rank=1, attempts=[])

    monkeypatch.setenv(SCOUT_CLIENT_KEY_ENV, FAKE_SECRET)
    monkeypatch.setenv(_KEY, FAKE_SECRET)
    app = create_app()
    tfake = ReplyFake()
    app.state.translate_service = TranslateService(
        TranslateModel(tfake.complete, rank_source=tfake), InMemoryTranslateLedger())
    treq = validate_translate_input({
        "user_hash": USER_HASH, "content_type": "comment",
        "source_text": "안녕하세요. 봄날의 작은 공연입니다.", "target_lang": "en"})
    system, user = render_translate_prompt(treq)
    tres = TestClient(app).post(
        "/api/pilot/v1/tasks/translate",
        json={"user_hash": USER_HASH, "content_type": "comment",
              "source_text": "안녕하세요. 봄날의 작은 공연입니다.", "target_lang": "en"},
        headers={"x-padiem-app-id": "lovetree", "x-padiem-app-key": FAKE_SECRET})
    assert tres.json()["translated_text"] == good["translated_text"]

    client, _ledger = make_client(monkeypatch, GenericReplyFake())
    gres = post(client, generic_request(
        system=system, messages=[{"role": "user", "content": user}]))
    assert gres.status_code == 200
    assert json.loads(gres.json()["text"]) == good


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


def _install_walk(monkeypatch, *, reasoning_supported=True):
    import app.pilot.reasoning_policy as policy

    def fake_resolve(model_id, product_tier="free"):
        return _decision("rank-one", ["rank-two"])

    monkeypatch.setattr(router_core, "resolve_manual_route", fake_resolve)
    monkeypatch.setattr(tier_fallback, "effective_tier_default", lambda: "rank-one")
    monkeypatch.setattr(
        policy, "reasoning_effort_for_model",
        lambda model_id: "high" if reasoning_supported else None)


def _stream(events):
    async def gen():
        for event in events:
            yield event

    return gen()


def _text_stream(text):
    return _stream([StreamEvent(delta_content=text), StreamEvent(done=True)])


def _client(fake_call):
    return FormalFreeGenericTaskClient(
        caller=fake_call, first_byte_seconds=1.0, attempt_seconds=5.0, budget_seconds=10.0)


def test_rank_client_plain_text_success(monkeypatch):
    _install_walk(monkeypatch)
    client = _client(lambda **kw: _text_stream("그냥 답"))
    result = asyncio.run(client.complete(
        system="s", messages=[{"role": "user", "content": "u"}]))
    assert str(result) == "그냥 답"
    assert result.rank == 1


def test_rank_client_schema_match_success(monkeypatch):
    _install_walk(monkeypatch)
    client = _client(lambda **kw: _text_stream('{"scope": "tree"}'))
    result = asyncio.run(client.complete(
        system="s", messages=[{"role": "user", "content": "u"}],
        response_schema=copy.deepcopy(SCHEMA)))
    assert json.loads(str(result)) == {"scope": "tree"}


def test_rank_client_schema_mismatch_falls_to_next_rank(monkeypatch):
    _install_walk(monkeypatch)
    captured = []

    def fake_call(**kwargs):
        captured.append(kwargs)
        if kwargs["model_id"] == "rank-one":
            return _text_stream('{"scope": "elsewhere"}')
        return _text_stream('{"scope": "collected"}')

    result = asyncio.run(_client(fake_call).complete(
        system="s", messages=[{"role": "user", "content": "u"}],
        response_schema=copy.deepcopy(SCHEMA)))
    assert [call["model_id"] for call in captured] == ["rank-one", "rank-two"]
    assert result.rank == 2
    assert json.loads(str(result)) == {"scope": "collected"}


def test_rank_client_all_schema_mismatch_is_format_failure(monkeypatch):
    _install_walk(monkeypatch)
    client = _client(lambda **kw: _text_stream('{"scope": "elsewhere"}'))
    with pytest.raises(GenericFormatFailure):
        asyncio.run(client.complete(
            system="s", messages=[{"role": "user", "content": "u"}],
            response_schema=copy.deepcopy(SCHEMA)))


def test_rank_client_all_errors_is_model_unavailable(monkeypatch):
    _install_walk(monkeypatch)

    def fake_call(**kwargs):
        raise RuntimeError("boom")

    with pytest.raises(GenericModelUnavailable):
        asyncio.run(_client(fake_call).complete(
            system="s", messages=[{"role": "user", "content": "u"}]))


def test_rank_client_reasoning_effort_only_when_supported(monkeypatch):
    _install_walk(monkeypatch, reasoning_supported=True)
    captured = []

    def fake_call(**kwargs):
        captured.append(kwargs)
        return _text_stream("답")

    asyncio.run(_client(fake_call).complete(
        system="s", messages=[{"role": "user", "content": "u"}], reasoning_effort="low"))
    assert captured[0]["conversation_depth"] == WireDepth(effort="low")

    _install_walk(monkeypatch, reasoning_supported=False)
    captured.clear()
    asyncio.run(_client(fake_call).complete(
        system="s", messages=[{"role": "user", "content": "u"}], reasoning_effort="low"))
    assert captured[0]["conversation_depth"] == WireDepth()


def _declared_tool(name="pick_scope"):
    return {"type": "function", "function": {"name": name, "parameters": SCHEMA}}


def _sse_frames(response):
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    return [
        (event.removeprefix("event: "), json.loads(data.removeprefix("data: ")))
        for event, data in (frame.splitlines() for frame in response.text.strip().split("\n\n"))
    ]


def _fake_stream_client(monkeypatch, caller, *, first_byte=1.0):
    _install_walk(monkeypatch)
    monkeypatch.setattr(tool_channel, "require_stream_tool_wire", lambda *_: None)
    upstream = FormalFreeGenericTaskClient(caller=caller, first_byte_seconds=first_byte)
    return make_client(monkeypatch, upstream)


def test_explicit_nonstream_preserves_response_bytes(monkeypatch):
    fake = FakeComplete("답")
    client, _ = make_client(monkeypatch, fake)
    client.app.state.generic_task_service.clock = lambda: 0.0
    original = post(client)
    _, ledger = make_client(monkeypatch, fake)
    client.app.state.generic_task_service.ledger = ledger
    explicit = post(client, generic_request(stream=False))
    assert original.status_code == explicit.status_code == 200
    assert original.content == explicit.content


def test_stream_emits_ordered_deltas_and_ledger_id(monkeypatch):
    client, ledger = _fake_stream_client(monkeypatch, lambda **_: _stream([
        StreamEvent(delta_content="첫 "), StreamEvent(delta_content="내용"),
        StreamEvent(done=True),
    ]))
    frames = _sse_frames(post(client, generic_request(stream=True)))
    assert [name for name, _ in frames] == ["start", "first_content", "delta", "delta", "complete"]
    assert [data["delta"] for name, data in frames if name == "delta"] == ["첫 ", "내용"]
    final = frames[-1][1]
    assert final["attempt_id"] == ledger.rows[0]["id"]
    assert final["status"] == "ok"
    assert final["tool_call"] is None


def test_generic_rejects_more_than_shared_tool_limit(monkeypatch):
    fake = FakeComplete("unused")
    client, _ = make_client(monkeypatch, fake)
    tools = [_declared_tool(f"tool_{index}") for index in range(tool_channel.MAX_TOOL_DEFINITIONS + 1)]
    response = post(client, generic_request(stream=True, tools=tools))
    assert response.status_code == 400
    assert {"field": "tools", "reason": "invalid_value"} in response.json()["error"]["details"]
    assert not fake.calls


@pytest.mark.parametrize("arguments,with_text", [('{"scope":"tree"}', False), ('{"scope":"tree","extra":1}', True)])
def test_stream_surfaces_only_a_schema_valid_tool(monkeypatch, arguments, with_text):
    def caller(**kwargs):
        assert kwargs["tools"][0]["function"]["name"] == "pick_scope"
        events = [StreamEvent(delta_content="답")] if with_text else []
        events.extend([StreamEvent(tool_call=StreamToolCall("call_a", "pick_scope", arguments, 0)),
                       StreamEvent(done=True)])
        return _stream(events)

    client, ledger = _fake_stream_client(monkeypatch, caller)
    frames = _sse_frames(post(client, generic_request(stream=True, tools=[_declared_tool()])))
    assert frames[-1][1]["tools_supported"] is True
    assert frames[-1][1]["tool_call"] == (None if with_text else {
        "name": "pick_scope", "arguments": {"scope": "tree"},
    })
    assert frames[-1][1]["attempt_id"] == ledger.rows[0]["id"]
    if not with_text:
        assert [name for name, _ in frames] == ["start", "first_content", "complete"]


def test_stream_first_content_timeout_preserves_http_502(monkeypatch):
    async def silent(**_):
        yield StreamEvent(delta_thought="not content")
        await asyncio.Event().wait()

    client, ledger = _fake_stream_client(monkeypatch, silent, first_byte=0.01)
    response = post(client, generic_request(stream=True))
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "generic_model_unavailable"
    assert response.json()["attempt_id"] == ledger.rows[0]["id"]


async def _drive_generic_asgi(client, *, release=None, disconnect=None):
    sent = []
    request = {"type": "http.request", "body": json.dumps(generic_request(stream=True)).encode()}

    async def receive():
        if request:
            message = request.copy()
            request.clear()
            return message
        if disconnect is not None:
            await disconnect.wait()
            return {"type": "http.disconnect"}
        await asyncio.Event().wait()
        raise AssertionError("the receive gate must not open")

    async def send(message):
        sent.append(message)
        if release is not None and message.get("body", b"").startswith(b"event: delta\n"):
            release.set()

    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1", "scheme": "http", "method": "POST",
        "path": PATH, "root_path": "", "query_string": b"",
        "headers": [(key.encode(), value.encode()) for key, value in AUTH.items()],
    }
    await asyncio.wait_for(client.app(scope, receive, send), timeout=2.0)
    return sent


@pytest.mark.asyncio
async def test_stream_sends_delta_before_provider_can_finish(monkeypatch):
    released = asyncio.Event()

    async def caller(**_):
        yield StreamEvent(delta_content="먼저")
        await released.wait()
        yield StreamEvent(done=True)

    client, _ = _fake_stream_client(monkeypatch, caller)
    sent = await _drive_generic_asgi(client, release=released)
    assert released.is_set()
    assert sent[0]["status"] == 200
    assert any(b'"status":"ok"' in message.get("body", b"") for message in sent)


@pytest.mark.asyncio
async def test_disconnect_before_first_content_closes_provider(monkeypatch):
    started = asyncio.Event()
    closed = asyncio.Event()

    async def caller(**_):
        try:
            started.set()
            await asyncio.Event().wait()
            yield StreamEvent(done=True)
        finally:
            closed.set()

    client, _ = _fake_stream_client(monkeypatch, caller, first_byte=10.0)
    await _drive_generic_asgi(client, disconnect=started)
    await asyncio.wait_for(closed.wait(), timeout=1.0)


@pytest.mark.asyncio
async def test_provider_cancellation_before_first_content_finishes_http(monkeypatch):
    async def caller(**_):
        yield StreamEvent(delta_thought="not content")
        raise asyncio.CancelledError()

    client, _ = _fake_stream_client(monkeypatch, caller)
    assert (await _drive_generic_asgi(client))[0]["status"] == 502


def test_valid_tool_only_can_be_returned_with_an_output_schema(monkeypatch):
    client, _ = _fake_stream_client(monkeypatch, lambda **_: _stream([
        StreamEvent(tool_call=StreamToolCall("call_a", "pick_scope", '{"scope":"tree"}', 0)),
        StreamEvent(done=True),
    ]))
    frames = _sse_frames(post(client, generic_request(
        stream=True, tools=[_declared_tool()], response_schema=SCHEMA)))
    assert frames[-1][1]["tool_call"] == {"name": "pick_scope", "arguments": {"scope": "tree"}}


@pytest.mark.parametrize("schema,value", [
    ({"enum": [1]}, "true"),
    ({"type": "array", "uniqueItems": True}, "[1, 1.0]"),
    ({"type": "string"}, '"\\ud800"'),
])
def test_tool_arguments_must_be_valid_and_safe_to_serialize(monkeypatch, schema, value):
    tool = _declared_tool()
    tool["function"]["parameters"] = {"type": "object", "properties": {"value": schema}}
    client, _ = _fake_stream_client(monkeypatch, lambda **_: _stream([
        StreamEvent(delta_content="답"),
        StreamEvent(tool_call=StreamToolCall("call_a", "pick_scope", '{"value":' + value + '}', 0)),
        StreamEvent(done=True),
    ]))
    result = post(client, generic_request(tools=[tool]))
    assert result.status_code == 200
    assert result.json()["tool_call"] is None


def test_sse_does_not_splice_a_fallback_after_visible_content(monkeypatch):
    called = []

    async def caller(**kwargs):
        called.append(kwargs["model_id"])
        yield StreamEvent(delta_content="부분 답")
        raise RuntimeError("stream interrupted")

    client, ledger = _fake_stream_client(monkeypatch, caller)
    frames = _sse_frames(post(client, generic_request(stream=True)))
    assert called == ["rank-one"]
    assert frames[-1][1]["status"] == "unavailable"
    assert frames[-1][1]["error"]["code"] == "generic_model_unavailable"
    assert frames[-1][1]["attempt_id"] == ledger.rows[0]["id"]


def test_sse_does_not_expose_rejected_output_schema_candidate(monkeypatch):
    def caller(**kwargs):
        scope = "wrong" if kwargs["model_id"] == "rank-one" else "tree"
        return _text_stream(json.dumps({"scope": scope}))

    client, _ = _fake_stream_client(monkeypatch, caller)
    frames = _sse_frames(post(client, generic_request(stream=True, response_schema=SCHEMA)))
    assert frames[0][1]["rank"] == 2
    assert [json.loads(data["delta"]) for name, data in frames if name == "delta"] == [{"scope": "tree"}]


def test_generic_rejects_tool_argument_patterns_before_upstream(monkeypatch):
    fake = FakeComplete("unused")
    client, ledger = make_client(monkeypatch, fake)
    tool = copy.deepcopy(_declared_tool())
    tool["function"]["parameters"]["properties"]["scope"]["pattern"] = "^tree$"
    response = post(client, generic_request(stream=True, tools=[tool]))
    assert response.status_code == 400
    assert response.json()["error"]["details"] == [{"field": "tools", "reason": "invalid_value"}]
    assert not fake.calls
    assert not ledger.rows


def test_sse_never_surfaces_multiple_tool_calls(monkeypatch):
    client, _ = _fake_stream_client(monkeypatch, lambda **_: _stream([
        StreamEvent(delta_content="답"),
        StreamEvent(tool_call=StreamToolCall("call_a", "pick_scope", '{"scope":"tree"}', 0)),
        StreamEvent(tool_call=StreamToolCall("call_b", "pick_scope", '{"scope":"tree"}', 1)),
        StreamEvent(done=True),
    ]))
    frames = _sse_frames(post(client, generic_request(stream=True, tools=[_declared_tool()])))
    assert frames[-1][1]["tools_supported"] is True
    assert frames[-1][1]["tool_call"] is None
