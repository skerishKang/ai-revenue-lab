"""Chain wall: a streamed candidate with successors behind it keeps one
first-byte window (15 s) for each of them.

12-22 production record (B14 call ledger, 3 days): 5 of 24 streamed turns ended
504 after the 1st candidate hit its 15 s first-byte wall, the 2nd candidate
held the rest of the 55 s chain to the wall (39.97 s, ``chain_budget``) and the
3rd candidate was recorded ``dispatched=false`` — never called.

Owner decision 2026-12-22: the wall of a streamed attempt that still has
successors is ``min(remaining, max(first byte 15 s, remaining - 15 s x
successors))``, the 40 s attempt budget still caps on top, and there is no
equal-share split — a healthy first candidate keeps at least its first-byte
window, and the goal is that the fourth candidate is reached even when the
first three spend their full window. "Every candidate is called" is not a
goal. The last candidate keeps its generous first-token budget (120 s), the
stream after the answer starts is untouched, and the completed lane is main's
code unchanged.

Pinned here:

* shipped numbers: 7 candidates → first wall 15 s; 3 candidates → 25 s;
  2 candidates → 40 s (unchanged); remaining below one window → the remaining
  time itself; last candidate → remaining (caller's generous rule);
* a 14 s answer start on a 7-candidate chain is not cut;
* three candidates that never start answering still leave the fourth called
  and answering;
* fast rejections walk the chain to the seventh candidate;
* 3 candidates: first wall 25 s, a thought-only second is cut at its wall and
  the third answers;
* the last candidate keeps its generous first-token budget and the stream
  after the answer text is not cut;
* the completed lane behaves like main: a long normal answer on the first
  candidate of a multi-candidate chain is not cut.

Time is shortened through the policy env bindings, so nothing waits on a real
15/40/55 second clock.
"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import replace

import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot import b14_runtime_config as rcfg
from app.pilot import platform as plat
from app.pilot import router_core
from app.pilot import stream_gateway as sg
from app.pilot.b14_timeout_policy import (
    B14TimeoutPolicy,
    stream_attempt_wall_seconds,
)
from app.pilot.errors import UpstreamRateLimited, UpstreamTimeout
from app.pilot.stream_types import StreamEvent

from _pilot_lane_paths import by_tail, chat_surface

CHAT_PATH = chat_surface()
STREAM_PATH = by_tail(("completion" + "s", "stream-preview"))
PROVIDER = "chain-reserve-synthetic"
CHAIN = [f"{PROVIDER}/model-{i}" for i in range(1, 8)]
BINDING_HINT = "synthetic-credential-not-a-secret-123456"


@pytest.fixture(autouse=True)
def _synthetic_chain_roster(monkeypatch):
    """Seven synthetic candidates on one keyless fixture Provider."""
    import app.pilot.catalog as cat
    import app.pilot.platform_secrets as ps

    base = next(iter(cat.CATALOG_BY_ID.values()))
    for index, model_id in enumerate(CHAIN, start=1):
        fixture = replace(
            base, model_id=model_id,
            upstream_model=f"{PROVIDER}/upstream-{index}",
            display_name="Synthetic chain fixture",
            provider="Fixture Test Provider", platform_provider_id=PROVIDER,
            capabilities=frozenset({"chat", "free"}),
            input_price_usd_per_1m=0.0, output_price_usd_per_1m=0.0,
        )
        monkeypatch.setitem(cat.CATALOG_BY_ID, model_id, fixture)
    spec = ps.PlatformProviderSpec(
        provider_id=PROVIDER, credential_source=ps.CredentialSource.NONE,
        credential_binding_name="", base_origin="https://chain-fixture.example/v1",
        allowed_hosts=("chain-fixture.example",),
    )
    monkeypatch.setitem(ps._PLATFORM_PROVIDERS, PROVIDER, spec)
    monkeypatch.setattr(
        router_core, "_credential_status_for",
        lambda cm: (True, "key_available", "platform_secret", PROVIDER),
    )
    monkeypatch.setattr(router_core, "_platform_secret_present", lambda cm: True)


@pytest.fixture(autouse=True)
def _live_runtime(monkeypatch):
    monkeypatch.delenv("B14_PROVIDER_MODE", raising=False)
    saved = rcfg.runtime_config.provider_mode
    rcfg.runtime_config.provider_mode = "live"
    yield
    rcfg.runtime_config.provider_mode = saved


def _policy_env(monkeypatch, *, first: float, attempt: float, chain: float,
                stream_first_token: float, idle: float) -> None:
    """The shipped numbers scaled down by 20 (15/40/55 s → 0.75/2.0/2.75 s)."""
    monkeypatch.setenv("BUSINESS14_FIRST_BYTE_TIMEOUT_SECONDS", str(first))
    monkeypatch.setenv("BUSINESS14_ATTEMPT_TIMEOUT_SECONDS", str(attempt))
    monkeypatch.setenv("BUSINESS14_CHAIN_BUDGET_SECONDS", str(chain))
    monkeypatch.setenv("BUSINESS14_STREAM_FIRST_TOKEN_TIMEOUT_SECONDS", str(stream_first_token))
    monkeypatch.setenv("BUSINESS14_STREAM_IDLE_TIMEOUT_SECONDS", str(idle))


def _install_chain(monkeypatch, size: int) -> list[str]:
    """Make the preview route walk the first ``size`` synthetic candidates."""
    chain = CHAIN[:size]
    original = sg.rcore.resolve_route

    def resolve_with_chain(model_id, opts=None, **kwargs):
        base = original(model_id, opts or {})
        return replace(
            base,
            reason_codes=[*base.reason_codes, "owner_selected_tier_fallback:free"],
            fallback_allowed=True,
            eligible_fallback=[
                {
                    "model_id": candidate,
                    "upstream_model": f"{PROVIDER}/upstream-{CHAIN.index(candidate) + 1}",
                    "provider": "Fixture Test Provider",
                    "platform_provider_id": PROVIDER,
                    "route_id": f"platform:{candidate}",
                    "reason": "owner_selected_tier_fallback",
                }
                for candidate in chain[1:]
            ],
        )

    monkeypatch.setattr(sg.rcore, "resolve_route", resolve_with_chain)
    return chain


def _stream_post(client, model: str):
    return client.post(STREAM_PATH, json={
        "model": model,
        "stream": True,
        "messages": [{"role": "user", "content": "hi"}],
    })


def _chat_post(client, model: str):
    return client.post(CHAT_PATH, json={
        "model": model,
        "messages": [{"role": "user", "content": "hi"}],
    })


def _frames(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        if line.startswith("data: ") and line[6:] != "[DONE]":
            out.append(json.loads(line[6:]))
    return out


# ------------------------------------------------------------------- the math
def test_the_shipped_numbers_keep_one_first_byte_window_per_successor():
    policy = B14TimeoutPolicy()  # 15 s first byte, 40 s attempt, 55 s chain
    assert (policy.first_byte_seconds, policy.attempt_seconds,
            policy.chain_budget_seconds) == (15.0, 40.0, 55.0)
    wall = stream_attempt_wall_seconds
    # Seven candidates: the first wall is its first-byte window, not 55/7.
    assert wall(policy, 55.0, 6) == 15.0
    assert min(policy.attempt_seconds, wall(policy, 55.0, 6)) == 15.0
    # Three candidates: 55 - 2 x 15 = 25 s.
    assert wall(policy, 55.0, 2) == 25.0
    # Two candidates: unchanged at the attempt budget.
    assert wall(policy, 55.0, 1) == 40.0
    # After the first spent its first-byte window.
    assert wall(policy, 40.0, 1) == 25.0
    # Less than one window left: the remaining time itself.
    assert wall(policy, 10.0, 1) == 10.0
    assert wall(policy, 10.0, 4) == 10.0
    # No successor (or nothing left): the remaining chain, unchanged.
    assert wall(policy, 55.0, 0) == 55.0


def test_three_full_windows_still_leave_the_fourth_candidate_a_wall():
    policy = B14TimeoutPolicy()
    remaining = policy.chain_budget_seconds
    for successors in (6, 5, 4):
        attempt = min(policy.attempt_seconds,
                      stream_attempt_wall_seconds(policy, remaining, successors))
        assert attempt == 15.0
        remaining -= attempt
    assert remaining == pytest.approx(10.0)
    fourth = min(policy.attempt_seconds,
                 stream_attempt_wall_seconds(policy, remaining, 3))
    assert fourth == pytest.approx(10.0)
    assert fourth > 0


# ------------------------------------------------------------ streaming lane
def test_a_fourteen_second_answer_start_is_not_cut_on_a_seven_candidate_chain(monkeypatch):
    _policy_env(monkeypatch, first=0.75, attempt=2.0, chain=2.75,
                stream_first_token=6.0, idle=1.5)
    chain = _install_chain(monkeypatch, 7)
    calls: list[str] = []

    async def fake_stream(**kwargs):
        calls.append(kwargs["model_id"])
        await asyncio.sleep(0.70)  # 14 s scaled: inside the 15 s first window
        yield StreamEvent(delta_content="first answer", model=kwargs["upstream_model"])
        yield StreamEvent(done=True)

    monkeypatch.setattr(sg, "stream_platform_chat_completions", fake_stream)
    with TestClient(create_app()) as client:
        response = _stream_post(client, chain[0])

    assert response.status_code == 200, response.text
    assert calls == [chain[0]]
    assert "first answer" in response.text
    assert "event: error" not in response.text


def test_three_candidates_that_never_start_still_leave_the_fourth_called_and_answering(
    monkeypatch,
):
    _policy_env(monkeypatch, first=0.75, attempt=2.0, chain=2.75,
                stream_first_token=6.0, idle=1.5)
    chain = _install_chain(monkeypatch, 7)
    calls: list[str] = []

    async def fake_stream(**kwargs):
        calls.append(kwargs["model_id"])
        if kwargs["model_id"] != chain[3]:
            while True:  # thinking only: never an answer start
                yield StreamEvent(delta_thought="생각 조각", model=kwargs["upstream_model"])
                await asyncio.sleep(0.005)
        yield StreamEvent(delta_content="fourth token", model=kwargs["upstream_model"])
        yield StreamEvent(done=True)

    monkeypatch.setattr(sg, "stream_platform_chat_completions", fake_stream)
    with TestClient(create_app()) as client:
        response = _stream_post(client, chain[0])

    assert response.status_code == 200, response.text
    assert calls == chain[:4]
    frames = _frames(response.text)
    assert frames[0]["choices"][0]["delta"]["content"] == "fourth token"
    assert frames[0]["business14"]["selected_model"] == chain[3]
    assert "event: error" not in response.text


def test_fast_rejections_walk_the_chain_to_the_seventh_candidate(monkeypatch):
    _policy_env(monkeypatch, first=0.75, attempt=2.0, chain=2.75,
                stream_first_token=6.0, idle=1.5)
    chain = _install_chain(monkeypatch, 7)
    calls: list[str] = []

    async def fake_stream(**kwargs):
        calls.append(kwargs["model_id"])
        if kwargs["model_id"] != chain[-1]:
            raise UpstreamRateLimited()
        yield StreamEvent(delta_content="seventh token", model=kwargs["upstream_model"])
        yield StreamEvent(done=True)

    monkeypatch.setattr(sg, "stream_platform_chat_completions", fake_stream)
    with TestClient(create_app()) as client:
        response = _stream_post(client, chain[0])

    assert response.status_code == 200, response.text
    assert calls == chain
    assert "seventh token" in response.text


def test_three_candidates_thought_only_second_is_cut_at_its_wall_and_the_third_answers(
    monkeypatch,
):
    """The 12-22 shape: first-byte timeout, thought-only second, third answers."""
    _policy_env(monkeypatch, first=0.75, attempt=2.0, chain=2.75,
                stream_first_token=6.0, idle=1.5)
    chain = _install_chain(monkeypatch, 3)
    calls: list[str] = []
    spans: dict[str, tuple[float, float]] = {}

    async def fake_stream(**kwargs):
        model = kwargs["model_id"]
        calls.append(model)
        started = time.monotonic()
        try:
            if model == chain[0]:
                await asyncio.sleep(0.70)
                raise UpstreamTimeout(timeout_reason="first_byte")
            if model == chain[1]:
                while True:
                    yield StreamEvent(delta_thought="생각 조각", model=kwargs["upstream_model"])
                    await asyncio.sleep(0.005)
            yield StreamEvent(delta_content="third token", model=kwargs["upstream_model"])
            yield StreamEvent(done=True)
        finally:
            spans[model] = (started, time.monotonic())

    monkeypatch.setattr(sg, "stream_platform_chat_completions", fake_stream)
    with TestClient(create_app()) as client:
        response = _stream_post(client, chain[0])

    assert response.status_code == 200, response.text
    assert calls == chain
    assert "third token" in response.text
    second_start, second_end = spans[chain[1]]
    # Its wall is 25 s scaled to 1.25: cut well before the 2.75 s chain end.
    assert 1.0 <= second_end - second_start < 2.0
    assert chain[2] in spans


def test_two_candidates_keep_the_same_wall_as_before(monkeypatch):
    _policy_env(monkeypatch, first=0.75, attempt=2.0, chain=2.75,
                stream_first_token=6.0, idle=1.5)
    chain = _install_chain(monkeypatch, 2)
    calls: list[str] = []
    spans: dict[str, tuple[float, float]] = {}

    async def fake_stream(**kwargs):
        model = kwargs["model_id"]
        calls.append(model)
        started = time.monotonic()
        try:
            if model == chain[0]:
                while True:  # burns its wall (40 s scaled to 0.40)
                    yield StreamEvent(delta_thought="생각 조각", model=kwargs["upstream_model"])
                    await asyncio.sleep(0.005)
            yield StreamEvent(delta_content="second token", model=kwargs["upstream_model"])
            yield StreamEvent(done=True)
        finally:
            spans[model] = (started, time.monotonic())

    monkeypatch.setattr(sg, "stream_platform_chat_completions", fake_stream)
    with TestClient(create_app()) as client:
        response = _stream_post(client, chain[0])

    assert response.status_code == 200, response.text
    assert calls == chain
    first_start, first_end = spans[chain[0]]
    # The first candidate kept its full 40 s attempt budget (2.0 scaled).
    assert first_end - first_start >= 1.8
    assert "second token" in response.text


def test_the_last_candidate_keeps_its_generous_first_token_budget(monkeypatch):
    _policy_env(monkeypatch, first=0.75, attempt=2.0, chain=2.75,
                stream_first_token=6.0, idle=1.5)
    chain = _install_chain(monkeypatch, 3)
    calls: list[str] = []

    async def fake_stream(**kwargs):
        model = kwargs["model_id"]
        calls.append(model)
        if model != chain[-1]:
            await asyncio.sleep(0.01)
            raise UpstreamTimeout(timeout_reason="first_byte")
        await asyncio.sleep(3.0)  # past the chain (2.75) and the attempt (2.0)
        yield StreamEvent(delta_content="slow last token", model=kwargs["upstream_model"])
        yield StreamEvent(done=True)

    monkeypatch.setattr(sg, "stream_platform_chat_completions", fake_stream)
    with TestClient(create_app()) as client:
        response = _stream_post(client, chain[0])

    assert response.status_code == 200, response.text
    assert calls == chain
    assert "slow last token" in response.text


def test_after_the_answer_text_starts_no_wall_cuts_the_reply(monkeypatch):
    _policy_env(monkeypatch, first=0.75, attempt=2.0, chain=2.75,
                stream_first_token=6.0, idle=1.5)
    chain = _install_chain(monkeypatch, 3)
    calls: list[str] = []

    async def fake_stream(**kwargs):
        calls.append(kwargs["model_id"])
        yield StreamEvent(delta_content="첫 답", model=kwargs["upstream_model"])
        for _ in range(8):
            await asyncio.sleep(0.35)
            yield StreamEvent(delta_content=" 더", model=kwargs["upstream_model"])
        yield StreamEvent(finish_reason="stop", model=kwargs["upstream_model"])
        yield StreamEvent(done=True)

    monkeypatch.setattr(sg, "stream_platform_chat_completions", fake_stream)
    with TestClient(create_app()) as client:
        response = _stream_post(client, chain[0])

    assert response.status_code == 200, response.text
    assert calls == [chain[0]]
    assert response.text.count(" 더") == 8
    assert "data: [DONE]" in response.text
    assert "event: error" not in response.text


# ------------------------------------------------------------ completed lane
def _ok(upstream_model: str) -> dict:
    return {
        "id": "cmpl-261222", "object": "chat.completion", "model": upstream_model,
        "choices": [{"index": 0, "finish_reason": "stop",
                     "message": {"role": "assistant", "content": "OK"}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 10, "total_tokens": 15},
        "_live": True,
        "_requested_upstream_model": upstream_model,
        "_actual_response_model": upstream_model,
    }


def test_the_completed_lane_is_unchanged_and_a_long_answer_is_not_cut(client, monkeypatch):
    """main's completed lane: the first candidate keeps min(40 s, remaining)."""
    _policy_env(monkeypatch, first=0.75, attempt=2.0, chain=2.75,
                stream_first_token=6.0, idle=1.5)
    chain = _install_chain(monkeypatch, 7)
    calls: list[str] = []

    async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages,
                   temperature=0.2, max_tokens=300, transport=None):
        calls.append(model_id)
        await asyncio.sleep(1.0)  # past the first-byte window, inside the attempt
        return _ok(upstream_model)

    monkeypatch.setattr(plat, "call_platform_chat_completions", fake)
    response = _chat_post(client, chain[0])

    assert response.status_code == 200, response.text
    # No successor reserve shortens the first candidate's completed attempt.
    assert calls == [chain[0]]


def test_the_completed_lane_still_walks_forward_when_a_candidate_fails(client, monkeypatch):
    _policy_env(monkeypatch, first=0.75, attempt=2.0, chain=2.75,
                stream_first_token=6.0, idle=1.5)
    chain = _install_chain(monkeypatch, 3)
    calls: list[str] = []

    async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages,
                   temperature=0.2, max_tokens=300, transport=None):
        calls.append(model_id)
        if model_id != chain[-1]:
            raise UpstreamRateLimited()
        await asyncio.sleep(0.12)
        return _ok(upstream_model)

    monkeypatch.setattr(plat, "call_platform_chat_completions", fake)
    response = _chat_post(client, chain[0])

    assert response.status_code == 200, response.text
    assert calls == chain
