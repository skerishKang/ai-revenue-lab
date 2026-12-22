"""#9632 backend: idle stalls end the attempt; thought-only stalls fall back.

Pinned here:
* a candidate that thinks but sends no answer text and then stalls/fails is
  still pre-answer, so the owner-tier chain falls back to the next candidate
  and the buffered thought never reaches the caller;
* a candidate that already sent answer text keeps the post-start rule: the
  stream ends with an error event and no other candidate is tried;
* a long thinking summary followed by the same stall still falls back
  (#10256: no buffered thought size turns thinking into an answer start);
* a thought followed by answer text on the same attempt still streams both.

No provider is contacted: the platform stream is monkeypatched and the
fallback candidate is read from the effective registry, never written here.
"""
from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot import stream_gateway
from app.pilot.b14_runtime_config import runtime_config as rcfg
from app.pilot.errors import UpstreamTimeout
from app.pilot.stream_types import StreamEvent
from _pilot_lane_paths import by_tail
from _registry_values import require_owner_document

require_owner_document()

STREAM_URL = by_tail(("completion" + "s", "stream-preview"))
FIXTURE_PROVIDER_ID = "stream-idle-9632-synthetic"
MODEL = f"{FIXTURE_PROVIDER_ID}/synthetic-stream-preview"
MODEL_UPSTREAM = f"{FIXTURE_PROVIDER_ID}/synthetic-stream-upstream"


@pytest.fixture(autouse=True)
def _synthetic_catalog_stream_route(monkeypatch):
    import app.pilot.catalog as cat
    import app.pilot.platform_secrets as ps

    base = next(iter(cat.CATALOG_BY_ID.values()))
    fixture = replace(
        base, model_id=MODEL, upstream_model=MODEL_UPSTREAM,
        display_name="Synthetic SSE test-only model",
        provider="Fixture Test Provider", platform_provider_id=FIXTURE_PROVIDER_ID,
        capabilities=frozenset({"chat", "free"}),
        input_price_usd_per_1m=0.0, output_price_usd_per_1m=0.0,
    )
    spec = ps.PlatformProviderSpec(
        provider_id=FIXTURE_PROVIDER_ID, credential_source=ps.CredentialSource.NONE,
        credential_binding_name="", base_origin="https://stream-fixture.example/v1",
        allowed_hosts=("stream-fixture.example",),
    )
    monkeypatch.setitem(cat.CATALOG_BY_ID, MODEL, fixture)
    monkeypatch.setitem(ps._PLATFORM_PROVIDERS, FIXTURE_PROVIDER_ID, spec)
    yield


@pytest.fixture(autouse=True)
def _reset_runtime_config(monkeypatch):
    monkeypatch.delenv("KILO_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("B14_PROVIDER_MODE", raising=False)
    saved = rcfg.provider_mode
    rcfg.provider_mode = "mock"
    yield
    rcfg.provider_mode = saved


def _fallback_candidate() -> dict:
    from app.pilot.catalog import get_catalog_by_id
    from app.pilot.model_registry_file import installed_model_ids
    from app.pilot.tier_fallback import effective_tier_fallback

    installed = installed_model_ids()
    for roster in effective_tier_fallback().values():
        candidates = [m for m in roster if m != MODEL and m in installed]
        if not candidates:
            continue
        model = get_catalog_by_id(candidates[0])
        if model is None or not model.enabled:
            continue
        return {
            "model_id": candidates[0],
            "upstream_model": model.upstream_model,
            "provider": model.provider,
            "platform_provider_id": model.platform_provider_id,
            "route_id": f"platform:{candidates[0]}",
            "reason": "owner_selected_tier_fallback",
        }
    raise RuntimeError("effective registry declares no owner tier fallback candidate")


def _install_fallback_pair(monkeypatch, fallback: dict) -> None:
    original = stream_gateway.rcore.resolve_route

    def resolve_with_tier_pair(model_id, opts):
        base = original(model_id, opts)
        return replace(
            base,
            reason_codes=[*base.reason_codes, "owner_selected_tier_fallback:free"],
            fallback_allowed=True,
            eligible_fallback=[fallback],
        )

    monkeypatch.setattr(stream_gateway.rcore, "resolve_route", resolve_with_tier_pair)
    original_catalog = stream_gateway.get_catalog_by_id

    def fixture_catalog(model_id):
        if model_id == fallback["model_id"]:
            return SimpleNamespace(
                model_id=fallback["model_id"], enabled=True,
                provider=fallback["provider"],
                upstream_model=fallback["upstream_model"],
                platform_provider_id=fallback["platform_provider_id"],
            )
        return original_catalog(model_id)

    monkeypatch.setattr(stream_gateway, "get_catalog_by_id", fixture_catalog)
    original_credential = stream_gateway.rcore._credential_status_for
    monkeypatch.setattr(
        stream_gateway.rcore, "_credential_status_for",
        lambda cm: (True, "key_available", "platform_secret", fallback["platform_provider_id"])
        if cm.model_id == fallback["model_id"] else original_credential(cm),
    )


def _payload() -> dict:
    return {
        "model": MODEL,
        "messages": [{"role": "user", "content": "synthetic offline fixture"}],
        "stream": True,
    }


def _json_data_frames(text: str) -> list[dict]:
    frames = []
    for line in text.splitlines():
        if line.startswith("data: ") and line[6:] != "[DONE]":
            frames.append(json.loads(line[6:]))
    return frames


def _run(monkeypatch, primary):
    """Drive one preview request: primary fake for MODEL, backup for the rest."""
    fallback = _fallback_candidate()
    _install_fallback_pair(monkeypatch, fallback)
    attempts: list[str] = []
    records: list = []
    monkeypatch.setattr(stream_gateway, "_enqueue_ledger", records.append)

    async def fake_stream(**kwargs):
        attempts.append(kwargs["model_id"])
        if kwargs["model_id"] == MODEL:
            async for event in primary(kwargs):
                yield event
            return
        yield StreamEvent(delta_content="backup token", model=kwargs["upstream_model"])
        yield StreamEvent(done=True)

    monkeypatch.setattr(stream_gateway, "stream_platform_chat_completions", fake_stream)
    rcfg.provider_mode = "live"
    with TestClient(create_app()) as client:
        response = client.post(STREAM_URL, json=_payload())
    return response, attempts, records, fallback


async def _thought_then_stall(kwargs):
    yield StreamEvent(delta_thought="생각 조각 하나", model=kwargs["upstream_model"])
    yield StreamEvent(delta_thought="생각 조각 둘", model=kwargs["upstream_model"])
    raise UpstreamTimeout(timeout_reason="stream_idle")


def test_thought_only_stall_falls_back_and_thought_never_reaches_caller(monkeypatch):
    response, attempts, records, fallback = _run(monkeypatch, _thought_then_stall)

    assert response.status_code == 200, response.text
    frames = _json_data_frames(response.text)
    assert frames[0]["choices"][0]["delta"]["content"] == "backup token"
    assert frames[0]["business14"]["selected_model"] == fallback["model_id"]
    assert frames[0]["business14"]["attempt_count"] == 2
    assert frames[0]["business14"]["fallback_used"] is True
    assert attempts == [MODEL, fallback["model_id"]]
    assert "생각 조각" not in response.text
    assert "data: [DONE]" in response.text
    # The ledger vocabulary maps stream_idle back to attempt_total (#9632).
    assert records and records[-1].attempts[0].timeout_reason == "attempt_total"


async def _content_then_stall(kwargs):
    yield StreamEvent(delta_content="primary token", model=kwargs["upstream_model"])
    raise UpstreamTimeout(timeout_reason="stream_idle")


def test_answer_text_then_stall_is_terminal_without_fallback(monkeypatch):
    response, attempts, records, _fallback = _run(monkeypatch, _content_then_stall)

    assert response.status_code == 200, response.text
    assert "primary token" in response.text
    assert "backup token" not in response.text
    assert "event: error" in response.text
    assert '"after_stream_start":true' in response.text
    assert "data: [DONE]" not in response.text
    assert attempts == [MODEL]
    assert records and records[-1].attempts[0].timeout_reason == "attempt_total"


async def _long_thought_then_stall(kwargs):
    # #10256: a thinking summary of any length is still not answer text, so
    # the attempt never commits on it and the stall falls back as before.
    yield StreamEvent(
        delta_thought="x" * 9000,
        model=kwargs["upstream_model"],
    )
    raise UpstreamTimeout(timeout_reason="stream_idle")


def test_long_thought_then_stall_still_falls_back(monkeypatch):
    response, attempts, _records, fallback = _run(
        monkeypatch, _long_thought_then_stall,
    )

    assert response.status_code == 200, response.text
    frames = _json_data_frames(response.text)
    assert frames[0]["choices"][0]["delta"]["content"] == "backup token"
    assert frames[0]["business14"]["selected_model"] == fallback["model_id"]
    assert frames[0]["business14"]["fallback_used"] is True
    assert "xxxx" not in response.text
    assert attempts == [MODEL, fallback["model_id"]]
    assert "event: error" not in response.text


async def _thought_then_answer(kwargs):
    yield StreamEvent(delta_thought="thinking aloud", model=kwargs["upstream_model"])
    yield StreamEvent(delta_content="the answer", model=kwargs["upstream_model"])
    yield StreamEvent(done=True)


def test_thought_then_answer_on_one_attempt_streams_both(monkeypatch):
    response, attempts, _records, _fallback = _run(monkeypatch, _thought_then_answer)

    assert response.status_code == 200, response.text
    assert "thinking aloud" in response.text
    assert "the answer" in response.text
    assert response.text.index("thinking aloud") < response.text.index("the answer")
    assert "data: [DONE]" in response.text
    assert attempts == [MODEL]
