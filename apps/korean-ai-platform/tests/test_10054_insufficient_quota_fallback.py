"""#10054 — a provider that cannot serve now (HTTP 402 / insufficient_quota)
advances the grade chain instead of ending the turn.

12-18 deployment verification: the first candidate of a grade answered HTTP 402
``insufficient_quota`` (balance exhausted) and B14 ended the turn with 502
``upstream_client_error`` without walking the rest of the roster. A balance or
quota refusal belongs with the candidate-level failures the walk already skips
(the way a 429 does), while a request-content rejection (400/409/413/422) stays
terminal and a failure after the first visible stream token keeps its behaviour.
The public error code and status for an exhausted chain are unchanged.
"""
from __future__ import annotations

import json

import httpx
import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot import b14_runtime_config as rcfg
from app.pilot import platform as plat
from app.pilot import platform_secrets as ps
from app.pilot import router_core
from app.pilot import stream_gateway as sg
from app.pilot.call_ledger import LedgerDraft
from app.pilot.catalog import get_catalog_by_id
from app.pilot.errors import (
    MalformedUpstreamResponse,
    UpstreamClientError,
    UpstreamRateLimited,
)
from app.pilot.stream_types import StreamEvent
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
    # Both the env binding (read per call by the platform adapter) and the
    # runtime config singleton (read by the gateway metadata and the stream
    # ledger gate) say live, so no ledger row is dropped as a mock run.
    monkeypatch.setenv("B14_PROVIDER_MODE", "live")
    monkeypatch.setattr(rcfg.runtime_config, "provider_mode", "live")
    monkeypatch.setenv(_primary_binding(), "sk-free-primary-0123456789abcdef")
    _ready(monkeypatch)


def _ok(upstream_model: str) -> dict:
    return {
        "id": "cmpl-10054",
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


def _present_candidate_credentials(monkeypatch, model_ids) -> None:
    """A synthetic (non-secret) binding value for every candidate Provider."""
    for model_id in model_ids:
        model = get_catalog_by_id(model_id)
        spec = ps.get_platform_provider(model.platform_provider_id)
        binding = getattr(spec, "credential_binding_name", "")
        if binding:
            monkeypatch.setenv(binding, "synthetic-credential-not-a-secret-123456")


def _sse(model: str, content: str) -> bytes:
    frames = [
        {"model": model, "choices": [{"delta": {"content": content}, "finish_reason": None}]},
        {"model": model, "choices": [{"delta": {}, "finish_reason": "stop"}]},
    ]
    return b"".join(
        ("data: " + json.dumps(frame) + "\n\n").encode() for frame in frames
    ) + b"data: [DONE]\n\n"


def _post(client):
    return client.post(
        CHAT_PATH,
        json={
            "model": FREE_PRIMARY,
            "messages": [{"role": "user", "content": "hi"}],
            "business14": dict(OPTIONS),
        },
    )


# ------------------------------------------------------- adapter classification
@pytest.mark.parametrize(("status", "body", "expected_reason"), [
    (402, "", "upstream_http_402"),
    (402, '{"error":{"type":"insufficient_quota","message":"balance"}}',
     "upstream_insufficient_quota"),
    (402, '{"error":{"code":"insufficient_quota"}}', "upstream_insufficient_quota"),
    (400, '{"error":{"type":"insufficient_quota"}}', "upstream_insufficient_quota"),
    (400, '{"error":{"code":"quota_exceeded"}}', "upstream_insufficient_quota"),
])
def test_the_adapter_marks_a_balance_refusal_as_skippable(status, body, expected_reason):
    with pytest.raises(UpstreamClientError) as raised:
        plat._raise_upstream_error(status, "example", body)
    exc = raised.value
    # The public mapping is unchanged: 502 upstream_client_error.
    assert exc.code == "upstream_client_error"
    assert exc.status_code == 502
    assert exc.reason == expected_reason
    assert router_core.is_error_fallback_allowed(exc.code, reason=exc.reason) is True


def test_a_request_content_4xx_now_advances_with_its_reason():
    """Owner decision 2026-12-22: a request-content 4xx is that candidate's
    own failure, so its reason now advances instead of staying terminal. The
    reason itself is unchanged (``upstream_http_400`` / ``upstream_http_422``)."""
    with pytest.raises(UpstreamClientError) as raised_400:
        plat._raise_upstream_error(400, "example", '{"error":{"type":"invalid_request_error"}}')
    assert raised_400.value.code == "upstream_client_error"
    assert raised_400.value.reason == "upstream_http_400"
    assert router_core.is_error_fallback_allowed(
        raised_400.value.code, reason=raised_400.value.reason) is True

    with pytest.raises(UpstreamClientError) as raised_422:
        plat._raise_upstream_error(422, "example", '{"error":{"type":"invalid_request_error"}}')
    assert raised_422.value.reason == "upstream_http_422"
    assert router_core.is_error_fallback_allowed(
        raised_422.value.code, reason=raised_422.value.reason) is True

    # 429 keeps its own class and reason (the existing skip path).
    with pytest.raises(UpstreamRateLimited):
        plat._raise_upstream_error(429, "example", "")


def test_the_fallback_policy_allows_every_upstream_status_beside_the_existing_skips():
    """Owner decision 2026-12-22: every upstream status — request-content 4xx
    included — advances. The blocked set is now the pre-dispatch rejections and
    the unknown internal exception only."""
    allowed = [
        ("upstream_client_error", "upstream_http_400"),
        ("upstream_client_error", "upstream_http_402"),
        ("upstream_client_error", "upstream_http_409"),
        ("upstream_client_error", "upstream_http_413"),
        ("upstream_client_error", "upstream_http_422"),
        ("upstream_client_error", "upstream_insufficient_quota"),
        # #7389 skips stay exactly as they were.
        ("upstream_client_error", "upstream_http_401"),
        ("upstream_client_error", "upstream_http_403"),
        ("upstream_client_error", "upstream_http_404"),
        ("upstream_client_error", "upstream_http_429"),
        ("malformed_upstream_response", "upstream_http_400"),
        ("malformed_upstream_response", "unexpected_http_status"),
        ("upstream_response_too_large", None),
        ("missing_provider_key", None),
        ("placeholder_key_rejected", None),
        ("model_not_found", None),
        ("model_disabled", None),
        ("unsupported_model", None),
    ]
    blocked = [
        # A pre-dispatch rejection of the request itself stays terminal.
        ("invalid_body", None),
        ("invalid_request", None),
        ("pilot_not_configured", None),
        ("no_safe_route", None),
        # An unknown internal exception fails closed.
        ("internal_error", None),
        ("unknown_future_code", None),
    ]
    for code, reason in allowed:
        assert router_core.is_error_fallback_allowed(code, reason=reason) is True, (code, reason)
    for code, reason in blocked:
        assert router_core.is_error_fallback_allowed(code, reason=reason) is False, (code, reason)


async def test_the_completed_adapter_turns_a_402_body_into_the_skippable_error(monkeypatch):
    _setup(monkeypatch)
    _present_candidate_credentials(monkeypatch, (FREE_PRIMARY,))
    model = get_catalog_by_id(FREE_PRIMARY)

    def responder(_request):
        return httpx.Response(
            402,
            json={"error": {"type": "insufficient_quota", "message": "balance"}},
            headers={"content-type": "application/json"},
        )

    with pytest.raises(UpstreamClientError) as raised:
        await plat.call_platform_chat_completions(
            model_id=FREE_PRIMARY,
            upstream_model=model.upstream_model,
            provider=model.provider,
            platform_provider_id=model.platform_provider_id,
            messages=[{"role": "user", "content": "hi"}],
            temperature=None,
            max_tokens=50,
            transport=httpx.MockTransport(responder),
        )
    exc = raised.value
    assert exc.code == "upstream_client_error"
    assert exc.status_code == 502
    assert exc.reason == "upstream_insufficient_quota"
    assert exc.upstream_status == 402
    assert router_core.is_error_fallback_allowed(exc.code, reason=exc.reason) is True


# --------------------------------------------------------------- completed lane
def test_a_402_primary_advances_and_the_skipped_attempt_is_in_the_ledger(client, monkeypatch):
    _setup(monkeypatch)
    calls: list[str] = []
    attempts: list[dict] = []

    async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages,
                   temperature=0.2, max_tokens=300, transport=None):
        calls.append(model_id)
        if len(calls) == 1:
            raise UpstreamClientError(402)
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
    business = response.json()["business14"]
    assert business["fallback_used"] is True
    assert business["attempt_count"] == 2
    assert business["attempt_evidence"][0]["error_code"] == "upstream_client_error"
    assert business["attempt_evidence"][1]["outcome"] == "success"
    assert [row["outcome"] for row in attempts] == ["error", "success"]
    # The skipped candidate stays in the ledger with its model and reason.
    assert attempts[0]["model_id"] == FREE_PRIMARY
    assert attempts[0]["error_code"] == "upstream_client_error"
    assert attempts[0]["http_status"] == 402


def test_every_candidate_402_keeps_the_existing_error_code(client, monkeypatch):
    _setup(monkeypatch)
    calls: list[str] = []

    async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages,
                   temperature=0.2, max_tokens=300, transport=None):
        calls.append(model_id)
        raise UpstreamClientError(402)

    monkeypatch.setattr(plat, "call_platform_chat_completions", fake)
    response = _post(client)

    assert calls == [FREE_PRIMARY, *FREE_ROSTER]
    assert response.status_code == 502
    body = response.json()
    assert body["error"]["code"] == "upstream_client_error"
    assert body["error"]["attempt_count"] == len(calls)


@pytest.mark.parametrize(("failure", "expected_code"), [
    (MalformedUpstreamResponse("upstream_http_400"), "malformed_upstream_response"),
    (UpstreamClientError(422), "upstream_client_error"),
])
def test_a_request_content_rejection_advances_to_the_next_candidate(
    client, monkeypatch, failure, expected_code,
):
    """Owner decision 2026-12-22: a request-content 4xx is that candidate's
    own failure, so the walk advances to the next-ranked candidate. The old
    name (…_stops_at_the_first_candidate) pinned the pre-decision rule."""
    _setup(monkeypatch)
    calls: list[str] = []

    async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages,
                   temperature=0.2, max_tokens=300, transport=None):
        calls.append(model_id)
        raise failure

    monkeypatch.setattr(plat, "call_platform_chat_completions", fake)
    response = _post(client)

    assert calls == [FREE_PRIMARY, *FREE_ROSTER]
    assert response.status_code == 502
    assert response.json()["error"]["code"] == expected_code


# ------------------------------------------------------------------ stream lane
def test_stream_real_adapter_402_body_advances_to_the_next_candidate(monkeypatch):
    _setup(monkeypatch)
    _present_candidate_credentials(monkeypatch, (FREE_PRIMARY, *FREE_ROSTER))
    primary_upstream = get_catalog_by_id(FREE_PRIMARY).upstream_model
    backup_upstream = get_catalog_by_id(FREE_ROSTER[0]).upstream_model
    seen: list[str] = []

    def responder(request):
        model = json.loads(request.content)["model"]
        seen.append(model)
        if model == primary_upstream:
            return httpx.Response(
                402,
                json={"error": {"type": "insufficient_quota", "message": "balance"}},
                headers={"content-type": "application/json"},
            )
        return httpx.Response(
            200,
            content=_sse(model, "backup token"),
            headers={"content-type": "text/event-stream"},
        )

    app = create_app()
    app.state.stream_transport = httpx.MockTransport(responder)
    with TestClient(app) as client:
        response = _stream_post(client)

    assert response.status_code == 200, response.text
    assert seen == [primary_upstream, backup_upstream]
    assert "backup token" in response.text
    assert "data: [DONE]" in response.text



def _stream_client(monkeypatch, stream):
    records: list = []
    monkeypatch.setattr(sg, "stream_platform_chat_completions", stream)
    monkeypatch.setattr(sg, "_enqueue_ledger", records.append)
    app = create_app()
    return TestClient(app), records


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


def _data_frames(text: str) -> list[dict]:
    frames: list[dict] = []
    for line in text.splitlines():
        if not line.startswith("data: "):
            continue
        value = line[6:]
        if value == "[DONE]":
            continue
        frames.append(json.loads(value))
    return frames


def test_stream_a_402_primary_advances_and_the_skipped_attempt_is_in_the_ledger(
    monkeypatch,
):
    _setup(monkeypatch)
    calls: list[str] = []

    async def fake_stream(**kwargs):
        calls.append(kwargs["model_id"])
        if kwargs["model_id"] == FREE_PRIMARY:
            raise UpstreamClientError(402)
        yield StreamEvent(delta_content="backup token", model=kwargs["upstream_model"])
        yield StreamEvent(done=True)

    client, records = _stream_client(monkeypatch, fake_stream)
    with client:
        response = _stream_post(client)

    assert response.status_code == 200, response.text
    frames = _data_frames(response.text)
    assert frames[0]["choices"][0]["delta"]["content"] == "backup token"
    metadata = frames[0]["business14"]
    assert metadata["selected_model"] == FREE_ROSTER[0]
    assert metadata["attempt_count"] == 2
    assert metadata["fallback_used"] is True
    assert calls == [FREE_PRIMARY, FREE_ROSTER[0]]
    assert "data: [DONE]" in response.text
    # The skipped attempt survived into the ledger with model and reason.
    assert records
    ledger_attempts = records[-1].attempts
    assert [row.outcome for row in ledger_attempts] == ["error", "success"]
    assert ledger_attempts[0].model_id == FREE_PRIMARY
    assert ledger_attempts[0].error_code == "upstream_client_error"
    assert ledger_attempts[0].http_status == 402


def test_stream_every_candidate_402_keeps_the_existing_error_code(monkeypatch):
    _setup(monkeypatch)
    calls: list[str] = []

    async def fake_stream(**kwargs):
        calls.append(kwargs["model_id"])
        raise UpstreamClientError(402)
        yield StreamEvent(done=True)  # pragma: no cover - keeps this an async generator

    client, _records = _stream_client(monkeypatch, fake_stream)
    with client:
        response = _stream_post(client)

    assert calls == [FREE_PRIMARY, *FREE_ROSTER]
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "upstream_client_error"


@pytest.mark.parametrize(("failure", "expected_code"), [
    (MalformedUpstreamResponse("upstream_http_400"), "malformed_upstream_response"),
    (UpstreamClientError(422), "upstream_client_error"),
])
def test_stream_a_request_content_rejection_advances_to_the_next_candidate(
    monkeypatch, failure, expected_code,
):
    """Owner decision 2026-12-22: a request-content 4xx before the first token
    is that candidate's own failure, so the streaming walk advances. The old
    name (…_stops_at_the_first_candidate) pinned the pre-decision rule."""
    _setup(monkeypatch)
    calls: list[str] = []

    async def fake_stream(**kwargs):
        calls.append(kwargs["model_id"])
        raise failure
        yield StreamEvent(done=True)  # pragma: no cover - keeps this an async generator

    client, _records = _stream_client(monkeypatch, fake_stream)
    with client:
        response = _stream_post(client)

    assert calls == [FREE_PRIMARY, *FREE_ROSTER]
    assert response.status_code == 502
    assert response.json()["error"]["code"] == expected_code


def test_stream_failure_after_the_first_visible_token_keeps_the_existing_behaviour(
    monkeypatch,
):
    _setup(monkeypatch)
    calls: list[str] = []

    async def fake_stream(**kwargs):
        calls.append(kwargs["model_id"])
        yield StreamEvent(delta_content="primary token", model=kwargs["upstream_model"])
        raise UpstreamClientError(402)

    client, _records = _stream_client(monkeypatch, fake_stream)
    with client:
        response = _stream_post(client)

    assert response.status_code == 200, response.text
    assert "primary token" in response.text
    assert "event: error" in response.text
    assert '"after_stream_start":true' in response.text
    assert calls == [FREE_PRIMARY]
    assert "data: [DONE]" not in response.text
