"""Owner decision 2026-12-22 — a candidate that fails for ANY
candidate-attributable reason advances to the next-ranked candidate at once.

The walk used to stop the whole chain on a request-content 4xx
(400/409/413/422), an unclassifiable upstream status, an oversize response, or
a candidate's own provisioning problem. One candidate's defect must not take
down the whole grade chain: every one of those failures now advances, with no
same-candidate retry and no wait.

Pinned here:

* advancing classes (400/409/413/422, a bare client error whose body is
  unclassifiable → unexpected_http_status, oversize response, missing key,
  rejected placeholder key, unknown/disabled model, model that cannot serve
  the request): the next roster candidate answers and the walk succeeds;
* terminal classes (invalid_body/invalid_request, pilot_not_configured,
  no_safe_route, unknown internal exception): the walk stops at the first
  candidate;
* the last candidate returns its own error, with the public code mapping
  unchanged;
* the streaming walk follows the same rule before the first visible token and
  keeps its post-token behaviour;
* the attempt evidence keeps the reason each candidate was skipped
  (http_status on the failed attempt, as #10054 introduced);
* no same-candidate retry is granted for the newly advancing classes (the
  final candidate's own retry contract stays untouched).

No provider is contacted: the platform adapter is patched directly.
"""
from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot import b14_runtime_config as rcfg
from app.pilot import platform as plat
from app.pilot import router_core
from app.pilot.call_ledger import LedgerDraft
from app.pilot.errors import (
    InvalidRequest,
    MalformedUpstreamResponse,
    MissingProviderKey,
    ModelDisabled,
    ModelNotFound,
    NoSafeRoute,
    PilotError,
    PlaceholderKeyRejected,
    UnsupportedModel,
    UpstreamClientError,
    UpstreamResponseTooLarge,
)
from app.pilot.stream_types import StreamEvent
from app.pilot import stream_gateway as sg
from app.pilot.tier_fallback import effective_tier_default, effective_tier_fallback

from _pilot_lane_paths import by_tail, chat_surface
from _registry_values import provider_of, provider_row

CHAT_PATH = chat_surface()
STREAM_PATH = by_tail(("completion" + "s", "stream-preview"))
FREE_PRIMARY = effective_tier_default()
FREE_ROSTER = tuple(effective_tier_fallback()["free"])
OPTIONS = {"product_tier": "free"}


def _primary_binding() -> str:
    return provider_row(provider_of(FREE_PRIMARY))["credential_binding_name"]


def _ready(monkeypatch) -> None:
    monkeypatch.setattr(
        router_core, "_credential_status_for",
        lambda cm: (True, "present", "platform_secret", cm.platform_provider_id),
    )
    monkeypatch.setattr(router_core, "_platform_secret_present", lambda cm: True)


def _setup(monkeypatch) -> None:
    monkeypatch.setenv("B14_PROVIDER_MODE", "live")
    monkeypatch.setattr(rcfg.runtime_config, "provider_mode", "live")
    monkeypatch.setenv(_primary_binding(), "sk-free-primary-0123456789abcdef")
    _ready(monkeypatch)


def _ok(upstream_model: str) -> dict:
    return {
        "id": "cmpl-261222",
        "object": "chat.completion",
        "model": upstream_model,
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": "OK"},
            "finish_reason": "stop",
        }],
        "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
        "_live": True,
        "_requested_upstream_model": upstream_model,
        "_actual_response_model": upstream_model,
    }


def _post(client):
    return client.post(
        CHAT_PATH,
        json={
            "model": FREE_PRIMARY,
            "messages": [{"role": "user", "content": "hi"}],
            "business14": dict(OPTIONS),
        },
    )


def _stream_post(client):
    return client.post(
        STREAM_PATH,
        json={
            "model": FREE_PRIMARY,
            "stream": True,
            "messages": [{"role": "user", "content": "hi"}],
            "business14": dict(OPTIONS),
        },
    )


# --------------------------------------------------------------- policy matrix
def test_the_decision_matrix_names_every_advancing_and_terminal_code():
    advancing = [
        # Upstream statuses: request-content 4xx and any other answer.
        ("upstream_client_error", "upstream_http_400"),
        ("upstream_client_error", "upstream_http_409"),
        ("upstream_client_error", "upstream_http_413"),
        ("upstream_client_error", "upstream_http_422"),
        ("malformed_upstream_response", "unexpected_http_status"),
        ("upstream_response_too_large", None),
        # Candidate provisioning problems.
        ("missing_provider_key", None),
        ("placeholder_key_rejected", None),
        ("model_not_found", None),
        ("model_disabled", None),
        ("unsupported_model", None),
    ]
    terminal = [
        # The request itself rejected before any dispatch.
        ("invalid_body", None),
        ("invalid_request", None),
        ("pilot_not_configured", None),
        ("no_safe_route", None),
        # An unknown internal exception fails closed.
        ("internal_error", None),
    ]
    for code, reason in advancing:
        assert router_core.is_error_fallback_allowed(code, reason=reason) is True, (code, reason)
    for code, reason in terminal:
        assert router_core.is_error_fallback_allowed(code, reason=reason) is False, (code, reason)


def test_the_adapter_classifies_a_400_as_a_skippable_upstream_answer():
    with pytest.raises(UpstreamClientError) as raised:
        plat._raise_upstream_error(400, "example", '{"error":{"type":"invalid_request_error"}}')
    exc = raised.value
    assert exc.code == "upstream_client_error"
    assert exc.reason == "upstream_http_400"
    assert exc.upstream_status == 400
    assert router_core.is_error_fallback_allowed(exc.code, reason=exc.reason) is True


# ------------------------------------------------------------ completed walk
@pytest.mark.parametrize("failure", [
    UpstreamClientError(400),
    UpstreamClientError(409),
    UpstreamClientError(413),
    UpstreamClientError(422),
    MalformedUpstreamResponse("unexpected_http_status"),
    UpstreamResponseTooLarge(1024),
    MissingProviderKey(),
    PlaceholderKeyRejected(),
    ModelNotFound(FREE_PRIMARY),
    ModelDisabled(FREE_PRIMARY),
    UnsupportedModel(FREE_PRIMARY),
])
def test_every_candidate_attributable_failure_advances_and_the_next_candidate_answers(
    client, monkeypatch, failure,
):
    _setup(monkeypatch)
    calls: list[str] = []

    async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages,
                   temperature=0.2, max_tokens=300, transport=None):
        calls.append(model_id)
        if len(calls) == 1:
            raise failure
        return _ok(upstream_model)

    monkeypatch.setattr(plat, "call_platform_chat_completions", fake)
    response = _post(client)

    assert response.status_code == 200, response.text
    assert calls == [FREE_PRIMARY, FREE_ROSTER[0]]
    business = response.json()["business14"]
    assert business["fallback_used"] is True
    assert business["attempt_count"] == 2
    assert business["attempt_evidence"][0]["error_code"] == failure.code
    assert business["attempt_evidence"][1]["outcome"] == "success"


def test_the_skipped_attempt_keeps_the_upstream_status_in_the_evidence(
    client, monkeypatch,
):
    """The walk-out reason stays recorded the way #10054 records it."""
    _setup(monkeypatch)
    calls: list[str] = []
    attempts: list[dict] = []

    async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages,
                   temperature=0.2, max_tokens=300, transport=None):
        calls.append(model_id)
        if len(calls) == 1:
            raise UpstreamClientError(413)
        return _ok(upstream_model)

    original_record = LedgerDraft.record_attempt

    def capture(self, **kwargs):
        attempts.append(dict(kwargs))
        return original_record(self, **kwargs)

    monkeypatch.setattr(plat, "call_platform_chat_completions", fake)
    monkeypatch.setattr(LedgerDraft, "record_attempt", capture)
    response = _post(client)

    assert response.status_code == 200, response.text
    assert calls == [FREE_PRIMARY, FREE_ROSTER[0]]
    assert attempts[0]["error_code"] == "upstream_client_error"
    assert attempts[0]["http_status"] == 413


@pytest.mark.parametrize("failure", [
    InvalidRequest("요청 형식이 올바르지 않습니다."),
    PilotError("pilot_not_configured", "Pilot가 설정되지 않았습니다.", 503),
    NoSafeRoute(),
])
def test_a_pre_dispatch_rejection_stops_the_walk_at_the_first_candidate(
    client, monkeypatch, failure,
):
    _setup(monkeypatch)
    calls: list[str] = []

    async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages,
                   temperature=0.2, max_tokens=300, transport=None):
        calls.append(model_id)
        raise failure

    monkeypatch.setattr(plat, "call_platform_chat_completions", fake)
    response = _post(client)

    assert calls == [FREE_PRIMARY]
    assert response.status_code == failure.status_code
    assert response.json()["error"]["code"] == failure.code


def test_an_unexpected_internal_exception_fails_closed(client, monkeypatch):
    _setup(monkeypatch)
    calls: list[str] = []

    async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages,
                   temperature=0.2, max_tokens=300, transport=None):
        calls.append(model_id)
        raise ValueError("unexpected")

    monkeypatch.setattr(plat, "call_platform_chat_completions", fake)
    response = _post(client)

    assert calls == [FREE_PRIMARY]
    assert response.status_code == 500
    body = response.json()["error"]
    assert body["code"] == "internal_error"
    assert body["fallback_used"] is False
    assert body["attempt_count"] == 1


def test_the_last_candidate_returns_its_own_error(client, monkeypatch):
    _setup(monkeypatch)
    calls: list[str] = []

    async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages,
                   temperature=0.2, max_tokens=300, transport=None):
        calls.append(model_id)
        raise UpstreamClientError(422)

    monkeypatch.setattr(plat, "call_platform_chat_completions", fake)
    response = _post(client)

    assert calls == [FREE_PRIMARY, *FREE_ROSTER]
    assert len(set(calls)) == len(calls)  # each candidate exactly once
    assert response.status_code == 502
    body = response.json()["error"]
    assert body["code"] == "upstream_client_error"
    assert body["attempt_count"] == len(calls)
    assert body["attempt_evidence"][-1]["error_code"] == "upstream_client_error"


def test_no_same_candidate_retry_is_granted_while_a_successor_remains(
    client, monkeypatch,
):
    """A 422 candidate with a next rank is never dispatched twice."""
    _setup(monkeypatch)
    calls: list[str] = []

    async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages,
                   temperature=0.2, max_tokens=300, transport=None):
        calls.append(model_id)
        if len(calls) <= 2:
            raise UpstreamClientError(422)
        return _ok(upstream_model)

    monkeypatch.setattr(plat, "call_platform_chat_completions", fake)
    response = _post(client)

    assert response.status_code == 200, response.text
    assert calls == [FREE_PRIMARY, FREE_ROSTER[0], FREE_ROSTER[1]]
    assert len(set(calls)) == len(calls)


# ------------------------------------------------------------ streaming walk
def _stream_client(monkeypatch, stream):
    monkeypatch.setattr(sg, "stream_platform_chat_completions", stream)
    app = create_app()
    return TestClient(app)


@pytest.mark.parametrize("failure", [
    UpstreamClientError(400),
    UpstreamClientError(409),
    UpstreamClientError(413),
    UpstreamClientError(422),
    MalformedUpstreamResponse("unexpected_http_status"),
    UpstreamResponseTooLarge(1024),
    MissingProviderKey(),
    PlaceholderKeyRejected(),
    ModelNotFound(FREE_PRIMARY),
    ModelDisabled(FREE_PRIMARY),
    UnsupportedModel(FREE_PRIMARY),
])
def test_stream_every_candidate_attributable_failure_advances_before_the_first_token(
    monkeypatch, failure,
):
    _setup(monkeypatch)
    calls: list[str] = []

    async def fake_stream(**kwargs):
        calls.append(kwargs["model_id"])
        if len(calls) == 1:
            raise failure
        yield StreamEvent(delta_content="backup token", model=kwargs["upstream_model"])
        yield StreamEvent(done=True)

    client = _stream_client(monkeypatch, fake_stream)
    with client:
        response = _stream_post(client)

    assert response.status_code == 200, response.text
    assert calls == [FREE_PRIMARY, FREE_ROSTER[0]]
    assert "backup token" in response.text
    assert "data: [DONE]" in response.text


def test_stream_a_pre_dispatch_rejection_stops_at_the_first_candidate(
    monkeypatch,
):
    _setup(monkeypatch)
    calls: list[str] = []

    async def fake_stream(**kwargs):
        calls.append(kwargs["model_id"])
        raise InvalidRequest("요청 형식이 올바르지 않습니다.")
        yield StreamEvent(done=True)  # pragma: no cover - keeps this an async generator

    client = _stream_client(monkeypatch, fake_stream)
    with client:
        response = _stream_post(client)

    assert calls == [FREE_PRIMARY]
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"


def test_stream_the_last_candidate_returns_its_own_error(monkeypatch):
    _setup(monkeypatch)
    calls: list[str] = []

    async def fake_stream(**kwargs):
        calls.append(kwargs["model_id"])
        raise UpstreamClientError(422)
        yield StreamEvent(done=True)  # pragma: no cover - keeps this an async generator

    client = _stream_client(monkeypatch, fake_stream)
    with client:
        response = _stream_post(client)

    assert calls == [FREE_PRIMARY, *FREE_ROSTER]
    assert len(set(calls)) == len(calls)
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "upstream_client_error"


@pytest.mark.parametrize(("status", "body", "rejected"), [
    (400, '{"error":{"code":"context_length_exceeded"}}', True),
    (413, '{"error":{"message":"request too large"}}', True),
    (400, '', False),
    (413, '{"error":', False),
    (400, '{}', False),
    (413, '{}', False),
    (400, '{"error":{"type":"insufficient_quota"}}', False),
    (413, '{"error":{"code":"quota_exceeded"}}', False),
    (402, '{}', False),
    (404, '{}', False),
])
def test_exhausted_request_refusal_is_explicit_on_both_surfaces(client, monkeypatch, status, body, rejected):
    _setup(monkeypatch)

    async def complete(**kwargs):
        plat._raise_upstream_error(status, "example", body)

    async def stream(**kwargs):
        plat._raise_upstream_error(status, "example", body)
        yield StreamEvent(done=True)  # pragma: no cover

    monkeypatch.setattr(plat, "call_platform_chat_completions", complete)
    with _stream_client(monkeypatch, stream) as streaming:
        for response in (_post(client), _stream_post(streaming)):
            assert response.status_code == 502
            error = response.json()["error"]
            assert error["code"] == "upstream_client_error"
            assert error.get("request_rejected", False) is rejected
            assert "upstream_insufficient_quota" not in response.text


def test_stream_a_failure_after_the_first_visible_token_stays_terminal(monkeypatch):
    _setup(monkeypatch)
    calls: list[str] = []

    async def fake_stream(**kwargs):
        calls.append(kwargs["model_id"])
        yield StreamEvent(delta_content="primary token", model=kwargs["upstream_model"])
        raise UpstreamClientError(422)

    client = _stream_client(monkeypatch, fake_stream)
    with client:
        response = _stream_post(client)

    assert response.status_code == 200, response.text
    assert "primary token" in response.text
    assert "event: error" in response.text
    assert '"after_stream_start":true' in response.text
    assert calls == [FREE_PRIMARY]
    assert "data: [DONE]" not in response.text
