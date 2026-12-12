"""#9865: failed answers may name their own retry wait, and pauses jitter.

Pinned here:

* ``Retry-After`` is read in both HTTP forms (seconds, HTTP date) and any
  unusable value (negative, absurd, fractional, malformed, already past) is
  ignored in favour of the fixed interval;
* the fixed pause and the asked wait both gain 0–50% jitter through an
  injected random draw, so the exact pause is testable;
* a 429 that carries a usable Retry-After becomes same-route retryable by
  the pre-answer policy, and the gateway retries it after the asked wait;
* when the asked wait no longer fits the remaining walk budget, the retry
  is skipped and the walk advances at once (no sleep, no extra call);
* the fallback order is unchanged: a retry never substitutes a candidate,
  and an over-budget wait advances in the declared order.

No provider is contacted: the adapter is replaced by a fake and the SSE
frames are built locally.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot import gateway as gw
from app.pilot import platform as plat
from app.pilot import stream_gateway as sg
from app.pilot.b14_runtime_config import runtime_config as rcfg
from app.pilot.call_ledger import token_evidence  # noqa: F401  (lane shape guard)
from app.pilot.deferred_writes import bind as bind_deferred, reset as reset_deferred
from app.pilot.errors import (
    UpstreamAuthFailed,
    UpstreamRateLimited,
    UpstreamServerError,
    UpstreamTimeout,
)
from app.pilot.prestream_retry import (
    PRESTREAM_RETRY_DELAY_SECONDS,
    PRESTREAM_RETRY_JITTER_FRACTION,
    is_prestream_retryable,
    jittered_delay,
    retry_after_seconds,
    retry_delay_for,
)
from app.pilot.stream_types import StreamEvent, StreamUsage

from _pilot_lane_paths import chat_surface
from _registry_values import a_dispatchable_row, model_row, model_rows, provider_of, provider_row

URL = chat_surface()
PREVIEW_URL = URL + "/stream-preview"

_ROW = a_dispatchable_row()
assert _ROW is not None
MODEL_ID = _ROW["id"]
BINDING = provider_row(provider_of(MODEL_ID))["credential_binding_name"]

#: The completed lane's own row: an enabled registry identity, never a retired one.
MODEL_ID_COMPLETED = next(row["id"] for row in model_rows() if row["enabled"])
_ROW_COMPLETED = model_row(MODEL_ID_COMPLETED)
BINDING_COMPLETED = provider_row(provider_of(MODEL_ID_COMPLETED))["credential_binding_name"]

#: A fixed instant for date-form headers: 2026-12-13 00:00:00 UTC.
_NOW = datetime(2026, 12, 13, 0, 0, 0, tzinfo=timezone.utc).timestamp()


@pytest.fixture(autouse=True)
def _live_lane(monkeypatch):
    """Live mode with a synthetic binding: no provider is reachable anyway."""
    saved_mode = rcfg.provider_mode
    monkeypatch.setattr(rcfg, "provider_mode", "live")
    monkeypatch.setenv("B14_PROVIDER_MODE", "live")
    monkeypatch.setenv(BINDING, "synthetic-credential-not-a-secret")
    monkeypatch.setenv(BINDING_COMPLETED, "synthetic-credential-not-a-secret")
    yield
    rcfg.provider_mode = saved_mode


@pytest.fixture(autouse=True)
def _deferred_scope():
    token = bind_deferred()
    try:
        yield
    finally:
        reset_deferred(token)


@pytest.fixture()
def sleeps(monkeypatch):
    """Record the retry pause without waiting for it."""
    seen: list[float] = []
    real_sleep = asyncio.sleep

    async def fake(seconds, *args, **kwargs):
        seen.append(seconds)
        return await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", fake)
    return seen


@pytest.fixture()
def no_jitter(monkeypatch):
    """Name the jitter draw: the pause is exactly base or asked (no spread)."""
    monkeypatch.setattr(gw, "retry_delay_for", _plain_delay)
    monkeypatch.setattr(sg, "retry_delay_for", _plain_delay)


def _plain_delay(exc, base_seconds, *, uniform=None):
    return retry_delay_for(exc, base_seconds, uniform=lambda _lo, _hi: 0.0)


# --------------------------------------------------------- Retry-After parse
def test_retry_after_seconds_form_is_read() -> None:
    assert retry_after_seconds({"Retry-After": "7"}, now_fn=lambda: _NOW) == 7.0
    assert retry_after_seconds({"retry-after": " 12 "}, now_fn=lambda: _NOW) == 12.0
    assert retry_after_seconds({"RETRY-AFTER": "0"}, now_fn=lambda: _NOW) == 0.0


def test_retry_after_date_form_is_read() -> None:
    assert retry_after_seconds(
        {"retry-after": "Sun, 13 Dec 2026 00:00:09 GMT"}, now_fn=lambda: _NOW
    ) == 9.0
    # a date already reached asks for no wait at all
    assert retry_after_seconds(
        {"retry-after": "Sun, 13 Dec 2026 00:00:09 GMT"},
        now_fn=lambda: _NOW + 60,
    ) is None


def test_retry_after_unusable_values_are_ignored() -> None:
    assert retry_after_seconds({"retry-after": "-3"}) is None
    assert retry_after_seconds({"retry-after": "999999"}) is None
    assert retry_after_seconds({"retry-after": "1.5"}) is None
    assert retry_after_seconds({"retry-after": "soon"}) is None
    assert retry_after_seconds({"retry-after": ""}) is None
    assert retry_after_seconds({"retry-after": "not-a-date"}) is None
    assert retry_after_seconds({}) is None
    assert retry_after_seconds(None) is None


# ------------------------------------------------------------------- jitter
def test_jitter_stays_within_zero_to_fifty_percent() -> None:
    assert PRESTREAM_RETRY_JITTER_FRACTION == 0.5
    assert jittered_delay(0.5, uniform=lambda _lo, _hi: 0.0) == 0.5
    assert jittered_delay(0.5, uniform=lambda _lo, hi: hi) == 0.75
    assert jittered_delay(2.0, uniform=lambda _lo, _hi: 0.25) == 2.5
    assert jittered_delay(0.0, uniform=lambda _lo, _hi: 0.5) == 0.0
    for _ in range(50):
        value = jittered_delay(1.0)
        assert 1.0 <= value <= 1.5


def test_retry_delay_prefers_the_asked_wait_and_jitters_it() -> None:
    asked = UpstreamRateLimited(headers={"retry-after": "3"})
    assert retry_delay_for(asked, 0.5, uniform=lambda _lo, _hi: 0.0) == 3.0
    assert retry_delay_for(asked, 0.5, uniform=lambda _lo, hi: hi) == 4.5

    unusable = UpstreamRateLimited(headers={"retry-after": "-3"})
    assert retry_delay_for(unusable, 0.5, uniform=lambda _lo, _hi: 0.0) == 0.5

    plain = UpstreamServerError()
    assert retry_delay_for(plain, 1.0, uniform=lambda _lo, hi: hi) == 1.5


def test_a_429_with_a_usable_wait_is_prestream_retryable() -> None:
    assert is_prestream_retryable(UpstreamRateLimited(headers={"retry-after": "3"}))
    assert not is_prestream_retryable(UpstreamRateLimited())
    assert not is_prestream_retryable(
        UpstreamRateLimited(headers={"retry-after": "soon"})
    )
    assert is_prestream_retryable(UpstreamServerError())
    assert not is_prestream_retryable(UpstreamAuthFailed())


# ------------------------------------------------------------- adapter carry
def test_the_adapter_carries_the_failed_response_headers() -> None:
    headers = {"retry-after": "5"}
    with pytest.raises(UpstreamRateLimited) as raised:
        plat._raise_upstream_error(429, "example", "", headers=headers)
    assert raised.value.retry_after_headers == headers
    assert raised.value.to_dict() == {
        "code": "upstream_rate_limited",
        "message": "Provider rate limit에 도달했습니다. 잠시 후 다시 시도하십시오.",
    }

    with pytest.raises(UpstreamServerError) as raised_5xx:
        plat._raise_upstream_error(503, "example", "", headers=headers)
    assert raised_5xx.value.retry_after_headers == headers


# ----------------------------------------------------------- completed lane
def _ok_response(upstream_model: str) -> dict:
    return {
        "id": "cmpl-9865",
        "object": "chat.completion",
        "model": upstream_model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "OK"},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12},
        "_live": True,
        "_requested_upstream_model": upstream_model,
        "_actual_response_model": upstream_model,
    }


def _install_completed(monkeypatch, behaviours):
    calls: list[dict] = []

    async def fake(*, model_id, upstream_model, provider, platform_provider_id,
                   messages, temperature=0.2, max_tokens=300, transport=None, **_kw):
        calls.append({"model_id": model_id})
        behaviour = behaviours[min(len(calls) - 1, len(behaviours) - 1)]
        if isinstance(behaviour, BaseException):
            raise behaviour
        return behaviour(upstream_model)

    monkeypatch.setattr(plat, "call_platform_chat_completions", fake)
    return calls


def _post_completed(business14=None):
    body = {
        "model": MODEL_ID_COMPLETED,
        "messages": [{"role": "user", "content": "hi"}],
    }
    if business14 is not None:
        body["business14"] = business14
    with TestClient(create_app()) as client:
        return client.post(URL, json=body)


def test_a_completed_429_with_retry_after_retries_after_the_asked_wait(
    monkeypatch, sleeps, no_jitter,
):
    asked = UpstreamRateLimited(headers={"retry-after": "3"})
    calls = _install_completed(monkeypatch, [asked, _ok_response])

    response = _post_completed({"max_retries": 2})

    assert response.status_code == 200, response.text
    assert len(calls) == 2
    assert sleeps == [3.0]
    biz14 = response.json()["business14"]
    assert biz14["attempt_count"] == 2
    assert biz14["fallback_used"] is False  # same route, not a substitution
    assert "upstream_retry:1" in biz14["reason_codes"]


def test_a_completed_429_without_a_usable_wait_is_not_retried(
    monkeypatch, sleeps, no_jitter,
):
    calls = _install_completed(monkeypatch, [UpstreamRateLimited(), _ok_response])

    response = _post_completed({"max_retries": 2})

    assert response.status_code == 429
    assert len(calls) == 1
    assert sleeps == []


def test_a_503_with_retry_after_waits_the_asked_time_on_the_same_route(
    monkeypatch, sleeps, no_jitter,
):
    failed = UpstreamServerError()
    failed.retry_after_headers = {"retry-after": "2"}
    calls = _install_completed(monkeypatch, [failed, _ok_response])

    response = _post_completed({"max_retries": 2})

    assert response.status_code == 200, response.text
    assert len(calls) == 2
    assert sleeps == [2.0]


def test_an_over_budget_retry_after_advances_without_waiting(
    monkeypatch, sleeps, no_jitter,
):
    """A wait the remaining budget cannot cover is skipped, never slept."""
    monkeypatch.setattr(gw, "_UPSTREAM_RETRY_BUDGET_SECONDS", 1.0)
    asked = UpstreamRateLimited(headers={"retry-after": "120"})
    calls = _install_completed(monkeypatch, [asked, _ok_response])

    response = _post_completed({"max_retries": 2})

    assert response.status_code == 429
    assert len(calls) == 1  # no same-route retry was dispatched
    assert sleeps == []  # and no wait was taken either
    error = response.json()["error"]
    assert not any(
        str(code).startswith("upstream_retry:") for code in error["reason_codes"]
    )
    assert error["attempt_count"] == 1


def test_a_unusable_retry_after_falls_back_to_the_fixed_jittered_interval(
    monkeypatch, sleeps,
):
    """No usable header: the fixed backoff, with its jitter, still applies."""
    failed = UpstreamServerError()
    failed.retry_after_headers = {"retry-after": "not-a-wait"}
    calls = _install_completed(monkeypatch, [failed, _ok_response])

    response = _post_completed({"max_retries": 2})

    assert response.status_code == 200, response.text
    assert len(calls) == 2
    assert len(sleeps) == 1
    assert 0.5 <= sleeps[0] <= 0.75  # fixed 0.5s plus 0–50% jitter


def test_the_fixed_backoff_gains_jitter_in_the_completed_lane(
    monkeypatch, sleeps,
):
    calls = _install_completed(monkeypatch, [UpstreamTimeout(), _ok_response])

    response = _post_completed({"max_retries": 2})

    assert response.status_code == 200, response.text
    assert len(calls) == 2
    assert len(sleeps) == 1
    assert 0.5 <= sleeps[0] <= 0.75


# --------------------------------------------------------------- stream lane
_OK_EVENTS = [
    StreamEvent(delta_content="답"),
    StreamEvent(finish_reason="stop", usage=StreamUsage(4, 6, 10)),
    StreamEvent(done=True),
]


def _fake_stream(behaviours, calls):
    def fake(**kwargs):
        calls.append(kwargs)
        behaviour = behaviours[min(len(calls) - 1, len(behaviours) - 1)]

        async def gen():
            if isinstance(behaviour, BaseException):
                raise behaviour
            for event in behaviour:
                yield event

        return gen()

    return fake


def _stream(monkeypatch, behaviours, calls):
    monkeypatch.setattr(sg, "stream_platform_chat_completions", _fake_stream(behaviours, calls))
    body = {
        "model": MODEL_ID,
        "messages": [{"role": "user", "content": "synthetic offline fixture"}],
        "stream": True,
    }
    with TestClient(create_app()) as client:
        return client.post(PREVIEW_URL, json=body)


def test_a_streamed_429_with_retry_after_retries_after_the_asked_wait(
    monkeypatch, sleeps, no_jitter,
):
    calls: list = []
    asked = UpstreamRateLimited(headers={"retry-after": "4"})
    response = _stream(monkeypatch, [asked, _OK_EVENTS], calls)

    assert response.status_code == 200, response.text
    assert len(calls) == 2
    assert {call["model_id"] for call in calls} == {MODEL_ID}
    assert sleeps == [4.0]


def test_a_streamed_503_with_retry_after_waits_the_asked_time(
    monkeypatch, sleeps, no_jitter,
):
    calls: list = []
    failed = UpstreamServerError()
    failed.retry_after_headers = {"retry-after": "2"}
    response = _stream(monkeypatch, [failed, _OK_EVENTS], calls)

    assert response.status_code == 200, response.text
    assert len(calls) == 2
    assert sleeps == [2.0]


def test_the_streamed_fixed_pause_gains_jitter(monkeypatch, sleeps):
    calls: list = []
    response = _stream(monkeypatch, [UpstreamServerError(), _OK_EVENTS], calls)

    assert response.status_code == 200, response.text
    assert len(calls) == 2
    assert len(sleeps) == 1
    assert PRESTREAM_RETRY_DELAY_SECONDS <= sleeps[0] <= (
        PRESTREAM_RETRY_DELAY_SECONDS * 1.5
    )
