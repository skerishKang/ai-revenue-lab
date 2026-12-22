"""#10256 — a failure before any visible answer always advances; buffered
thought is never an answer start.

12-22 production record: the first candidate timed out on its first byte, the
second opened HTTP 200 and sent only a ``{"error": ...}`` envelope, and the
turn ended 502 with candidates still left. The walk had already committed to
that candidate because its buffered thinking summary crossed a size cap, so
the error arrived "after start" and no successor was tried.

Pinned here: any ``upstream_http_<n>`` reason advances whatever the number is
(405/408/410/415/451 and 3xx included) while the request-level rejections and
unknown codes stay terminal; role-only chunks, a thinking summary of any
length, usage-only frames and keepalives are not an answer start, so an error
envelope after them advances; answer text or a tool call still commits the
attempt; the last candidate returns its own error; one chain in one test
(first-byte timeout → error envelope → the third answers); the completed lane
and the streaming router follow the same policy.

No provider is contacted: MockTransport SSE frames and patched adapters only.
"""
from __future__ import annotations

import asyncio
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
from app.pilot.catalog import get_catalog_by_id
from app.pilot.errors import (
    MalformedUpstreamResponse,
    UpstreamClientError,
)
from app.pilot.router_core import RouteDecision
from app.pilot.stream_types import StreamEvent
from app.pilot.streaming_router import stream_routed_chat_completions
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


def _setup(monkeypatch) -> None:
    """Live mode with synthetic bindings: no provider is reachable here."""
    monkeypatch.setenv("B14_PROVIDER_MODE", "live")
    monkeypatch.setattr(rcfg.runtime_config, "provider_mode", "live")
    monkeypatch.setenv(_primary_binding(), "synthetic-credential-not-a-secret")
    for model_id in (FREE_PRIMARY, *FREE_ROSTER):
        model = get_catalog_by_id(model_id)
        spec = ps.get_platform_provider(model.platform_provider_id)
        binding = getattr(spec, "credential_binding_name", "")
        if binding:
            monkeypatch.setenv(binding, "synthetic-credential-not-a-secret-123456")
    monkeypatch.setattr(
        router_core, "_credential_status_for",
        lambda cm: (True, "present", "platform_secret", cm.platform_provider_id),
    )
    monkeypatch.setattr(router_core, "_platform_secret_present", lambda cm: True)


def _ok(upstream_model: str) -> dict:
    return {
        "id": "cmpl-10256", "object": "chat.completion", "model": upstream_model,
        "choices": [{"index": 0, "finish_reason": "stop",
                     "message": {"role": "assistant", "content": "OK"}}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
        "_live": True,
        "_requested_upstream_model": upstream_model,
        "_actual_response_model": upstream_model,
    }


# ------------------------------------------------------------------ the policy
@pytest.mark.parametrize("status", [300, 302, 304, 405, 408, 410, 415, 418, 451, 499])
def test_every_upstream_status_number_advances(status):
    """The status number never decides the walk; the reason shape does."""
    with pytest.raises(UpstreamClientError) as raised:
        plat._raise_upstream_error(status, "example", "")
    exc = raised.value
    assert exc.code == "upstream_client_error"
    assert exc.reason == f"upstream_http_{status}"
    assert router_core.is_error_fallback_allowed(exc.code, reason=exc.reason) is True


@pytest.mark.parametrize("code", [
    "invalid_body",
    "invalid_request",
    "pilot_not_configured",
    "no_safe_route",
    "internal_error",
    "unknown_future_code",
])
def test_the_request_level_rejections_and_unknown_codes_stay_terminal(code):
    assert router_core.is_error_fallback_allowed(code, reason=None) is False
    # A status-shaped reason never lifts a terminal code out of its refusal.
    assert router_core.is_error_fallback_allowed(code, reason="upstream_http_405") is False


# --------------------------------------------------------------- completed lane
def _post(client):
    return client.post(
        CHAT_PATH,
        json={
            "model": FREE_PRIMARY,
            "messages": [{"role": "user", "content": "hi"}],
            "business14": dict(OPTIONS),
        },
    )


@pytest.mark.parametrize("status", [302, 405, 408, 410, 415, 451])
def test_the_completed_lane_advances_on_a_previously_unlisted_status(
    client, monkeypatch, status,
):
    _setup(monkeypatch)
    calls: list[str] = []

    async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages,
                   temperature=0.2, max_tokens=300, transport=None):
        calls.append(model_id)
        if len(calls) == 1:
            raise UpstreamClientError(status)
        return _ok(upstream_model)

    monkeypatch.setattr(plat, "call_platform_chat_completions", fake)
    response = _post(client)

    assert response.status_code == 200, response.text
    assert calls == [FREE_PRIMARY, FREE_ROSTER[0]]
    business = response.json()["business14"]
    assert business["fallback_used"] is True
    assert business["attempt_count"] == 2
    assert business["attempt_evidence"][0]["error_code"] == "upstream_client_error"


# ---------------------------------------------------------------- stream lane
def _sse(*frames: dict) -> bytes:
    return b"".join(
        ("data: " + json.dumps(frame) + "\n\n").encode() for frame in frames
    ) + b"data: [DONE]\n\n"


def _answer(model: str, text: str) -> bytes:
    return _sse(
        {"model": model, "choices": [{"index": 0, "delta": {"content": text},
                                      "finish_reason": None}]},
        {"model": model, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    )


def _error_envelope(*prefix: dict) -> bytes:
    """HTTP 200, no answer byte, one provider error envelope."""
    return _sse(*prefix, {"error": {"message": "upstream failure", "code": 502}})


ROLE_ONLY = {"choices": [{"index": 0, "delta": {"role": "assistant"},
                          "finish_reason": None}]}
ROLE_EMPTY_CONTENT = {"choices": [{"index": 0, "delta": {"role": "assistant", "content": ""},
                                   "finish_reason": None}]}
THOUGHT = {"choices": [{"index": 0, "delta": {"reasoning_content": "생각 조각"},
                        "finish_reason": None}]}
#: One thought frame well past the size that used to commit the attempt.
LONG_THOUGHT = {"choices": [{"index": 0, "delta": {"reasoning_content": "가" * 9000},
                             "finish_reason": None}]}
USAGE_ONLY = {"choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 0,
                                       "total_tokens": 3}}
KEEPALIVE = {"choices": []}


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
        if line.startswith("data: ") and line[6:] != "[DONE]":
            frames.append(json.loads(line[6:]))
    return frames


def _chain_client(monkeypatch, routes):
    """A preview client whose MockTransport answers by upstream model name."""
    seen: list[str] = []

    def responder(request):
        model = json.loads(request.content)["model"]
        seen.append(model)
        body = routes(model)
        if isinstance(body, httpx.Response):
            return body
        return httpx.Response(
            200, content=body, headers={"content-type": "text/event-stream"},
        )

    app = create_app()
    app.state.stream_transport = httpx.MockTransport(responder)
    return app, seen


def _upstream(model_id: str) -> str:
    return get_catalog_by_id(model_id).upstream_model


@pytest.mark.parametrize("prelude", [
    (),                                             # the stream opens, then the error
    (ROLE_ONLY,),                                   # role-only chunk
    (ROLE_EMPTY_CONTENT,),                          # role chunk with empty content
    (THOUGHT,),                                     # a short thinking summary
    (THOUGHT, THOUGHT, THOUGHT),                    # several thought fragments
    (LONG_THOUGHT,),                                # past the old buffered-thought cap
    (USAGE_ONLY,),                                  # a usage-only frame
    (KEEPALIVE,),                                   # an empty keepalive frame
    (ROLE_ONLY, THOUGHT, USAGE_ONLY),               # all of them before the error
], ids=[
    "immediately", "role_only", "role_empty_content", "thought_short",
    "thought_several", "thought_past_old_cap", "usage_only", "keepalive",
    "role_thought_usage",
])
def test_an_error_envelope_before_any_visible_answer_advances(monkeypatch, prelude):
    _setup(monkeypatch)
    primary_upstream = _upstream(FREE_PRIMARY)
    backup_upstream = _upstream(FREE_ROSTER[0])

    def routes(model):
        if model == primary_upstream:
            return _error_envelope(*prelude)
        return _answer(model, "backup token")

    app, seen = _chain_client(monkeypatch, routes)
    with TestClient(app) as client:
        response = _stream_post(client)

    assert response.status_code == 200, response.text
    assert seen == [primary_upstream, backup_upstream]
    assert "backup token" in response.text
    assert "event: error" not in response.text
    assert "data: [DONE]" in response.text
    frames = _data_frames(response.text)
    assert frames[0]["choices"][0]["delta"]["content"] == "backup token"
    metadata = frames[0]["business14"]
    assert metadata["selected_model"] == FREE_ROSTER[0]
    assert metadata["attempt_count"] == 2
    assert metadata["fallback_used"] is True
    # Nothing the failed attempt buffered reaches the caller.
    assert "생각 조각" not in response.text
    assert "가가가" not in response.text


def test_answer_text_then_an_error_envelope_stays_terminal(monkeypatch):
    """Unchanged rule: once answer text went out, no other candidate answers."""
    _setup(monkeypatch)
    primary_upstream = _upstream(FREE_PRIMARY)
    backup_upstream = _upstream(FREE_ROSTER[0])

    def routes(model):
        if model == primary_upstream:
            return _error_envelope(
                {"choices": [{"index": 0, "delta": {"content": "primary token"},
                              "finish_reason": None}]},
            )
        return _answer(model, "backup token")

    app, seen = _chain_client(monkeypatch, routes)
    with TestClient(app) as client:
        response = _stream_post(client)

    assert response.status_code == 200, response.text
    assert seen == [primary_upstream]
    assert backup_upstream not in seen
    assert "primary token" in response.text
    assert "backup token" not in response.text
    assert "event: error" in response.text
    assert '"after_stream_start":true' in response.text
    assert "data: [DONE]" not in response.text


def test_thought_then_answer_text_then_an_error_envelope_stays_terminal(monkeypatch):
    """Buffered thought is emitted with the answer that commits the attempt."""
    _setup(monkeypatch)
    primary_upstream = _upstream(FREE_PRIMARY)
    backup_upstream = _upstream(FREE_ROSTER[0])

    def routes(model):
        if model == primary_upstream:
            return _error_envelope(
                THOUGHT,
                {"choices": [{"index": 0, "delta": {"content": "primary token"},
                              "finish_reason": None}]},
            )
        return _answer(model, "backup token")

    app, seen = _chain_client(monkeypatch, routes)
    with TestClient(app) as client:
        response = _stream_post(client)

    assert response.status_code == 200, response.text
    assert seen == [primary_upstream]
    assert backup_upstream not in seen
    assert "생각 조각" in response.text
    assert "primary token" in response.text
    assert "backup token" not in response.text
    assert "event: error" in response.text


def test_the_last_candidate_with_an_error_envelope_returns_its_own_error(
    monkeypatch, sleeps,
):
    _setup(monkeypatch)
    calls: list[str] = []

    async def fake_stream(**kwargs):
        calls.append(kwargs["model_id"])
        yield StreamEvent(delta_thought="생각 조각", model=kwargs["upstream_model"])
        raise MalformedUpstreamResponse("error_envelope")

    monkeypatch.setattr(sg, "stream_platform_chat_completions", fake_stream)
    app = create_app()
    with TestClient(app) as client:
        response = _stream_post(client)

    assert calls[:len(FREE_ROSTER) + 1] == [FREE_PRIMARY, *FREE_ROSTER]
    assert set(calls) == {FREE_PRIMARY, *FREE_ROSTER}
    # The same-route retry is the final candidate's privilege alone (#6724).
    assert calls[-1] == FREE_ROSTER[-1]
    assert len(sleeps) == 1
    assert response.status_code == 502
    body = response.json()["error"]
    assert body["code"] == "malformed_upstream_response"


class _StalledStream(httpx.AsyncByteStream):
    """HTTP 200 headers, then no byte arrives inside the attempt wall."""

    async def __aiter__(self):
        await asyncio.sleep(5)
        yield b"data: [DONE]\n\n"


@pytest.fixture()
def sleeps(monkeypatch):
    """Record the final candidate's same-route retry pause without waiting."""
    seen: list[float] = []
    real_sleep = asyncio.sleep

    async def fake(seconds, *args, **kwargs):
        seen.append(seconds)
        return await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", fake)
    return seen


def test_first_candidate_timeout_then_error_envelope_then_the_third_answers(
    monkeypatch, caplog,
):
    """The 12-22 production chain, in one test."""
    _setup(monkeypatch)
    monkeypatch.setenv("BUSINESS14_ATTEMPT_TIMEOUT_SECONDS", "0.05")
    monkeypatch.setenv("BUSINESS14_CHAIN_BUDGET_SECONDS", "60")
    monkeypatch.setenv("BUSINESS14_STREAM_FIRST_TOKEN_TIMEOUT_SECONDS", "30")
    monkeypatch.setenv("BUSINESS14_STREAM_IDLE_TIMEOUT_SECONDS", "30")
    primary_upstream = _upstream(FREE_PRIMARY)
    second_upstream = _upstream(FREE_ROSTER[0])
    third_upstream = _upstream(FREE_ROSTER[1])

    def routes(model):
        if model == primary_upstream:
            return httpx.Response(
                200, stream=_StalledStream(),
                headers={"content-type": "text/event-stream"},
            )
        if model == second_upstream:
            return _error_envelope(ROLE_ONLY, THOUGHT, LONG_THOUGHT)
        return _answer(model, "third token")

    app, seen = _chain_client(monkeypatch, routes)
    with TestClient(app) as client:
        response = _stream_post(client)

    assert response.status_code == 200, response.text
    assert seen == [primary_upstream, second_upstream, third_upstream]
    assert "third token" in response.text
    assert "event: error" not in response.text
    frames = _data_frames(response.text)
    metadata = frames[0]["business14"]
    assert metadata["selected_model"] == FREE_ROSTER[1]
    assert metadata["attempt_count"] == 3
    assert metadata["fallback_used"] is True
    skipped = [
        record.getMessage() for record in caplog.records
        if "stream_preview_pre_start_fallback" in record.getMessage()
    ]
    assert any("code=upstream_timeout" in line for line in skipped), skipped
    assert any(
        "code=malformed_upstream_response" in line for line in skipped
    ), skipped
    assert not any("post_start_error" in record.getMessage() for record in caplog.records)
    assert "가가가" not in response.text


# ----------------------------------------------------------------- the router
def _decision() -> RouteDecision:
    return RouteDecision(
        route_mode="manual",
        selected_provider="Stealth",
        selected_model="stealth/ox-alpha",
        selected_upstream_model="stealth/ox-alpha",
        selected_route_id="platform:stealth/ox-alpha",
        reason_codes=["owner_selected_tier_fallback:free"],
        fallback_allowed=True,
        eligible_fallback=[{
            "model_id": "next/ranked",
            "upstream_model": "next/ranked",
            "provider": "Next",
            "route_id": "platform:next/ranked",
            "reason": "owner_selected_tier_fallback",
        }],
        excluded_candidates=[],
        credential_available=True,
        credential_status="key_available",
        evidence_status="resolved_not_called",
        request_id="b14req_10256",
        provider_mode="live",
    )


async def _collect(stream_call):
    return [
        event
        async for event in stream_routed_chat_completions(
            decision=_decision(),
            messages=[{"role": "user", "content": "hi"}],
            temperature=0.2,
            max_tokens=64,
            stream_call=stream_call,
        )
    ]


@pytest.mark.asyncio
async def test_the_streaming_router_buffers_thought_and_advances_on_an_error_envelope():
    calls: list[str] = []

    def stream_call(**kwargs):
        calls.append(kwargs["model_id"])

        async def first():
            yield StreamEvent(delta_content="", model=kwargs["upstream_model"])
            yield StreamEvent(delta_thought="생각 조각", model=kwargs["upstream_model"])
            raise MalformedUpstreamResponse("error_envelope")

        async def second():
            yield StreamEvent(delta_content="backup token", model=kwargs["upstream_model"])
            yield StreamEvent(done=True)

        return first() if len(calls) == 1 else second()

    events = await _collect(stream_call)

    assert calls == ["stealth/ox-alpha", "next/ranked"]
    content = [event.delta_content for event in events if event.delta_content]
    assert content == ["backup token"]
    assert all(event.error_code != "malformed_upstream_response" for event in events)
    assert events[-1].committed is True
    assert events[-1].done is True
