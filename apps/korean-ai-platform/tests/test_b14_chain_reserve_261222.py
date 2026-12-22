"""Chain reserve: a candidate with a successor behind it cannot spend the
successor's turn.

12-22 production record (B14 call ledger, 3 days): 5 of 24 streamed turns ended
504 after the 1st candidate hit its 15 s first-byte wall, the 2nd candidate
held the rest of the 55 s chain to the wall (39.97 s, ``chain_budget``), and the
3rd candidate was recorded with ``dispatched=false`` — never called. The
completed lane had the same shape: a 40 s first candidate leaves 15 s for the
second and nothing for the third.

Pinned here:

* while a candidate remains behind this attempt, the attempt keeps one
  configured first-byte window (15 s) for every successor and never drops
  below an equal share of what is left — the shipped numbers are asserted
  directly (55 s chain: 2 candidates → 40 s unchanged, 3 candidates → 25 s,
  six candidates → 9.17 s each, last candidate → whole remaining chain);
* streamed: first candidate first-byte timeout → second candidate streams only
  its thinking → it is cut at its reserved wall → the third candidate answers;
* streamed: every candidate is called even when every earlier one is slow;
* streamed: once answer text went out the reserved wall never cuts the reply;
* streamed: the last candidate keeps its generous first-token budget and is
  not clipped by the chain budget;
* completed: every candidate is called even when the earlier ones are slow,
  and a long normal answer on the last candidate is not cut.

Time is shortened through the policy env bindings (or the policy object), so
nothing here waits on a real 15/40/55 second clock.
"""
from __future__ import annotations

import asyncio
import time

import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot import b14_runtime_config as rcfg
from app.pilot import platform as plat
from app.pilot import platform_secrets as ps
from app.pilot import router_core
from app.pilot import stream_gateway as sg
from app.pilot.b14_timeout_policy import (
    B14TimeoutPolicy,
    attempt_wall_seconds,
    successor_reserve_seconds,
)
from app.pilot.catalog import get_catalog_by_id
from app.pilot.errors import UpstreamServerError, UpstreamTimeout
from app.pilot.stream_types import StreamEvent
from app.pilot.tier_fallback import (
    effective_tier_default,
    effective_tier_fallback,
    tier_primary_for_grade,
)

from _pilot_lane_paths import by_tail, chat_surface
from _registry_values import provider_of, provider_row

CHAT_PATH = chat_surface()
STREAM_PATH = by_tail(("completion" + "s", "stream-preview"))
FREE_PRIMARY = effective_tier_default()
FREE_ROSTER = tuple(effective_tier_fallback()["free"])
PLUS_PRIMARY = tier_primary_for_grade("plus") or FREE_PRIMARY
PLUS_ROSTER = tuple(effective_tier_fallback()["plus"])
#: The primary is never repeated as its own fallback, so the plus walk is the
#: primary followed by the rest of its roster.
PLUS_CHAIN = (PLUS_PRIMARY, *[m for m in PLUS_ROSTER if m != PLUS_PRIMARY])


# ------------------------------------------------------------------- the math
def _shipped_policy() -> B14TimeoutPolicy:
    """The shipped numbers: 15 s first byte, 40 s attempt, 55 s chain."""
    return B14TimeoutPolicy()


def test_a_successor_keeps_one_first_byte_window_of_the_chain():
    policy = _shipped_policy()
    assert policy.first_byte_seconds == 15.0
    assert policy.attempt_seconds == 40.0
    assert policy.chain_budget_seconds == 55.0
    # Two candidates: unchanged — the first may use the whole attempt budget.
    assert attempt_wall_seconds(policy, 55.0, 1) == 40.0
    # Three candidates (the 12-22 shape): 55 - 2 x 15 = 25 s for the first.
    assert attempt_wall_seconds(policy, 55.0, 2) == 25.0
    # After the first spent its 15 s first-byte window: the second keeps the
    # third's window and the third still gets called.
    assert attempt_wall_seconds(policy, 40.0, 1) == 25.0
    assert 40.0 - attempt_wall_seconds(policy, 40.0, 1) >= policy.first_byte_seconds
    # No successor: the last candidate keeps the whole remaining chain.
    assert attempt_wall_seconds(policy, 55.0, 0) == 55.0
    assert successor_reserve_seconds(policy, 55.0, 0) == 0.0


def test_a_long_roster_splits_what_is_left_evenly_and_calls_everyone():
    policy = _shipped_policy()
    candidates = 6
    remaining = policy.chain_budget_seconds
    walls: list[float] = []
    for successors in range(candidates - 1, 0, -1):
        wall = min(policy.attempt_seconds, attempt_wall_seconds(policy, remaining, successors))
        fair_share = remaining / (successors + 1)
        assert wall >= fair_share - 1e-9
        assert successor_reserve_seconds(policy, remaining, successors) <= fair_share + 1e-9
        walls.append(wall)
        remaining -= wall
    # Every non-final candidate got its turn and the last one still has time.
    assert len(walls) == candidates - 1
    assert remaining > 0
    assert remaining == pytest.approx(policy.chain_budget_seconds / candidates, rel=0.05)


@pytest.mark.parametrize(("remaining", "successors"), [
    (55.0, 1), (55.0, 2), (55.0, 5), (40.0, 1), (15.0, 2), (3.0, 4),
])
def test_no_attempt_ever_drops_below_its_equal_share(remaining, successors):
    policy = _shipped_policy()
    wall = attempt_wall_seconds(policy, remaining, successors)
    assert wall >= remaining / (successors + 1) - 1e-9
    assert wall <= remaining


# ------------------------------------------------------------------ the fakes
def _setup(monkeypatch, *, primary: str, roster: tuple[str, ...]) -> None:
    """Live mode with synthetic bindings: no provider is reachable here."""
    monkeypatch.setenv("B14_PROVIDER_MODE", "live")
    monkeypatch.setattr(rcfg.runtime_config, "provider_mode", "live")
    for model_id in (primary, *roster):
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


def _policy_env(monkeypatch, *, first: float, attempt: float, chain: float,
                stream_first_token: float, idle: float) -> None:
    """Scale the shipped policy numbers down so no test waits on a real clock."""
    monkeypatch.setenv("BUSINESS14_FIRST_BYTE_TIMEOUT_SECONDS", str(first))
    monkeypatch.setenv("BUSINESS14_ATTEMPT_TIMEOUT_SECONDS", str(attempt))
    monkeypatch.setenv("BUSINESS14_CHAIN_BUDGET_SECONDS", str(chain))
    monkeypatch.setenv("BUSINESS14_STREAM_FIRST_TOKEN_TIMEOUT_SECONDS", str(stream_first_token))
    monkeypatch.setenv("BUSINESS14_STREAM_IDLE_TIMEOUT_SECONDS", str(idle))


def _stream_post(client, *, model: str, tier: str):
    return client.post(
        STREAM_PATH,
        json={
            "model": model,
            "stream": True,
            "messages": [{"role": "user", "content": "hi"}],
            "business14": {"product_tier": tier},
        },
    )


def _chat_post(client, *, model: str, tier: str):
    return client.post(
        CHAT_PATH,
        json={
            "model": model,
            "messages": [{"role": "user", "content": "hi"}],
            "business14": {"product_tier": tier},
        },
    )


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


def _frames(text: str) -> list[dict]:
    import json

    out = []
    for line in text.splitlines():
        if line.startswith("data: ") and line[6:] != "[DONE]":
            out.append(json.loads(line[6:]))
    return out


# ------------------------------------------------------------ streaming lane
def test_a_thought_only_second_candidate_cannot_spend_the_third_candidates_turn(monkeypatch):
    """The 12-22 shape: first-byte timeout, thought-only second, third answers."""
    _setup(monkeypatch, primary=FREE_PRIMARY, roster=FREE_ROSTER)
    _policy_env(monkeypatch, first=0.05, attempt=0.5, chain=0.25,
                stream_first_token=0.5, idle=0.3)
    calls: list[str] = []
    spans: dict[str, tuple[float, float]] = {}

    async def fake_stream(**kwargs):
        model = kwargs["model_id"]
        calls.append(model)
        started = time.monotonic()
        try:
            if model == FREE_PRIMARY:
                await asyncio.sleep(0.02)
                raise UpstreamTimeout(timeout_reason="first_byte")
            if model == FREE_ROSTER[0]:
                while True:
                    yield StreamEvent(delta_thought="생각 조각", model=kwargs["upstream_model"])
                    await asyncio.sleep(0.01)
            yield StreamEvent(delta_content="third token", model=kwargs["upstream_model"])
            yield StreamEvent(done=True)
        finally:
            spans[model] = (started, time.monotonic())

    monkeypatch.setattr(sg, "stream_platform_chat_completions", fake_stream)
    with TestClient(create_app()) as client:
        response = _stream_post(client, model=FREE_PRIMARY, tier="free")

    assert response.status_code == 200, response.text
    assert calls == [FREE_PRIMARY, *FREE_ROSTER]
    frames = _frames(response.text)
    assert frames[0]["choices"][0]["delta"]["content"] == "third token"
    metadata = frames[0]["business14"]
    assert metadata["selected_model"] == FREE_ROSTER[1]
    assert metadata["fallback_used"] is True
    assert "event: error" not in response.text
    # The thought-only candidate was cut at its reserved wall, not at the end
    # of the chain budget: its span is shorter than the whole chain.
    second_start, second_end = spans[FREE_ROSTER[0]]
    assert second_end - second_start < 0.25
    # The third candidate was really dispatched (before the fix it never was).
    assert FREE_ROSTER[1] in spans
    assert "생각 조각" not in response.text


def test_every_candidate_is_called_even_when_every_earlier_one_is_slow(monkeypatch):
    _setup(monkeypatch, primary=PLUS_PRIMARY, roster=PLUS_ROSTER)
    _policy_env(monkeypatch, first=0.05, attempt=0.5, chain=0.30,
                stream_first_token=0.5, idle=0.3)
    chain = list(PLUS_CHAIN)
    calls: list[str] = []

    async def fake_stream(**kwargs):
        model = kwargs["model_id"]
        calls.append(model)
        if model != chain[-1]:
            while True:
                yield StreamEvent(delta_thought="생각 조각", model=kwargs["upstream_model"])
                await asyncio.sleep(0.005)
        yield StreamEvent(delta_content="last candidate token",
                          model=kwargs["upstream_model"])
        yield StreamEvent(done=True)

    monkeypatch.setattr(sg, "stream_platform_chat_completions", fake_stream)
    with TestClient(create_app()) as client:
        response = _stream_post(client, model=PLUS_PRIMARY, tier="plus")

    assert response.status_code == 200, response.text
    assert calls == chain
    assert "last candidate token" in response.text
    assert "event: error" not in response.text


def test_after_the_answer_text_starts_the_reserved_wall_never_cuts_the_reply(monkeypatch):
    _setup(monkeypatch, primary=FREE_PRIMARY, roster=FREE_ROSTER)
    _policy_env(monkeypatch, first=0.05, attempt=0.15, chain=0.25,
                stream_first_token=0.4, idle=0.35)
    calls: list[str] = []

    async def fake_stream(**kwargs):
        calls.append(kwargs["model_id"])
        yield StreamEvent(delta_content="첫 답", model=kwargs["upstream_model"])
        for _ in range(6):
            await asyncio.sleep(0.07)
            yield StreamEvent(delta_content=" 더", model=kwargs["upstream_model"])
        yield StreamEvent(finish_reason="stop", model=kwargs["upstream_model"])
        yield StreamEvent(done=True)

    monkeypatch.setattr(sg, "stream_platform_chat_completions", fake_stream)
    with TestClient(create_app()) as client:
        response = _stream_post(client, model=FREE_PRIMARY, tier="free")

    assert response.status_code == 200, response.text
    assert calls == [FREE_PRIMARY]
    assert "첫 답" in response.text
    assert response.text.count(" 더") == 6
    assert "data: [DONE]" in response.text
    assert "event: error" not in response.text


def test_the_last_candidate_still_waits_its_generous_first_token_budget(monkeypatch):
    _setup(monkeypatch, primary=FREE_PRIMARY, roster=FREE_ROSTER)
    _policy_env(monkeypatch, first=0.05, attempt=0.15, chain=0.25,
                stream_first_token=0.6, idle=0.5)
    calls: list[str] = []

    async def fake_stream(**kwargs):
        model = kwargs["model_id"]
        calls.append(model)
        if model != FREE_ROSTER[-1]:
            await asyncio.sleep(0.01)
            raise UpstreamTimeout(timeout_reason="first_byte")
        # Longer than the attempt budget and longer than the whole chain.
        await asyncio.sleep(0.35)
        yield StreamEvent(delta_content="slow last token", model=kwargs["upstream_model"])
        yield StreamEvent(done=True)

    monkeypatch.setattr(sg, "stream_platform_chat_completions", fake_stream)
    with TestClient(create_app()) as client:
        response = _stream_post(client, model=FREE_PRIMARY, tier="free")

    assert response.status_code == 200, response.text
    assert calls == [FREE_PRIMARY, *FREE_ROSTER]
    assert "slow last token" in response.text


# ------------------------------------------------------------ completed lane
def test_the_completed_lane_calls_every_candidate_when_the_earlier_ones_are_slow(
    client, monkeypatch,
):
    _setup(monkeypatch, primary=FREE_PRIMARY, roster=FREE_ROSTER)
    _policy_env(monkeypatch, first=0.05, attempt=0.5, chain=0.25,
                stream_first_token=0.5, idle=0.3)
    calls: list[str] = []

    async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages,
                   temperature=0.2, max_tokens=300, transport=None):
        calls.append(model_id)
        if model_id != FREE_ROSTER[-1]:
            await asyncio.sleep(0.5)  # slower than its reserved wall
        return _ok(upstream_model)

    monkeypatch.setattr(plat, "call_platform_chat_completions", fake)
    response = _chat_post(client, model=FREE_PRIMARY, tier="free")

    assert response.status_code == 200, response.text
    assert calls == [FREE_PRIMARY, *FREE_ROSTER]
    business = response.json()["business14"]
    assert business["fallback_used"] is True
    assert business["attempt_count"] == len(calls)


def test_a_long_completed_answer_on_the_only_candidate_is_not_cut(client, monkeypatch):
    """The completed first byte is the whole answer: the wall is not a 5 x cut."""
    _setup(monkeypatch, primary=FREE_PRIMARY, roster=FREE_ROSTER)
    _policy_env(monkeypatch, first=0.05, attempt=0.5, chain=0.4,
                stream_first_token=0.5, idle=0.3)
    single = FREE_ROSTER[0]  # a manual non-primary route has no fallback
    calls: list[str] = []

    async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages,
                   temperature=0.2, max_tokens=300, transport=None):
        calls.append(model_id)
        await asyncio.sleep(0.15)  # far past the first-byte window
        return _ok(upstream_model)

    monkeypatch.setattr(plat, "call_platform_chat_completions", fake)
    response = _chat_post(client, model=single, tier="free")

    assert response.status_code == 200, response.text
    assert calls == [single]


def test_a_long_completed_answer_on_the_last_candidate_of_a_chain_is_not_cut(
    client, monkeypatch,
):
    _setup(monkeypatch, primary=FREE_PRIMARY, roster=FREE_ROSTER)
    _policy_env(monkeypatch, first=0.05, attempt=0.5, chain=0.4,
                stream_first_token=0.5, idle=0.3)
    calls: list[str] = []

    async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages,
                   temperature=0.2, max_tokens=300, transport=None):
        calls.append(model_id)
        if model_id != FREE_ROSTER[-1]:
            raise UpstreamServerError()
        await asyncio.sleep(0.15)
        return _ok(upstream_model)

    monkeypatch.setattr(plat, "call_platform_chat_completions", fake)
    response = _chat_post(client, model=FREE_PRIMARY, tier="free")

    assert response.status_code == 200, response.text
    assert calls == [FREE_PRIMARY, *FREE_ROSTER]


def test_the_ledger_keeps_the_chain_label_for_the_wall_that_cut_the_attempt(
    client, monkeypatch,
):
    """A wall set by the chain (not by the attempt budget) keeps its own label."""
    _setup(monkeypatch, primary=FREE_PRIMARY, roster=FREE_ROSTER)
    _policy_env(monkeypatch, first=0.05, attempt=0.5, chain=0.25,
                stream_first_token=0.5, idle=0.3)

    async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages,
                   temperature=0.2, max_tokens=300, transport=None):
        if model_id != FREE_ROSTER[-1]:
            await asyncio.sleep(0.5)
        return _ok(upstream_model)

    monkeypatch.setattr(plat, "call_platform_chat_completions", fake)
    response = _chat_post(client, model=FREE_PRIMARY, tier="free")

    assert response.status_code == 200, response.text
    evidence = response.json()["business14"]["attempt_evidence"]
    assert evidence[0]["timeout_reason"] == "chain_budget"
    assert evidence[0]["outcome"] == "error"
    assert evidence[-1]["outcome"] == "success"


def test_the_provider_that_answered_fast_is_still_preferred(client, monkeypatch):
    """A healthy first candidate keeps the whole attempt budget it had before."""
    _setup(monkeypatch, primary=FREE_PRIMARY, roster=FREE_ROSTER)
    _policy_env(monkeypatch, first=0.05, attempt=0.5, chain=0.4,
                stream_first_token=0.5, idle=0.3)
    calls: list[str] = []

    async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages,
                   temperature=0.2, max_tokens=300, transport=None):
        calls.append(model_id)
        await asyncio.sleep(0.2)  # longer than a successor reserve would allow
        return _ok(upstream_model)

    monkeypatch.setattr(plat, "call_platform_chat_completions", fake)
    response = _chat_post(client, model=FREE_PRIMARY, tier="free")

    # 0.2 s fits inside the 3-candidate wall (0.4 - 2 x 0.05 = 0.30 s).
    assert response.status_code == 200, response.text
    assert calls == [FREE_PRIMARY]
