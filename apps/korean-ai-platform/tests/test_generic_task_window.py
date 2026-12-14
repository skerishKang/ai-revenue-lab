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
from app.pilot.stream_types import StreamEvent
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
