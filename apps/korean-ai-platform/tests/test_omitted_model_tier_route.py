"""Omitted model + validated product tier follows B14's own registry order."""
from __future__ import annotations

import json
from dataclasses import replace

import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot import gateway as gw
from app.pilot import stream_gateway
from app.pilot import tier_fallback
from app.pilot.b14_runtime_config import runtime_config as rcfg
from app.pilot.stream_types import StreamEvent
from _pilot_lane_paths import by_tail

STREAM_URL = by_tail(("completion" + "s", "stream-preview"))
PROVIDER_ID = "omitted-tier-synthetic"
PRIMARY_MODEL = f"{PROVIDER_ID}/primary"
PRIMARY_UPSTREAM = f"{PROVIDER_ID}/primary-upstream"
FALLBACK_MODEL = f"{PROVIDER_ID}/fallback"
FALLBACK_UPSTREAM = f"{PROVIDER_ID}/fallback-upstream"


@pytest.fixture(autouse=True)
def _tier_roster(monkeypatch):
    import app.pilot.catalog as cat
    from app.pilot import platform_secrets as ps

    base = next(iter(cat.CATALOG_BY_ID.values()))
    spec = ps.PlatformProviderSpec(
        provider_id=PROVIDER_ID, credential_source=ps.CredentialSource.NONE,
        credential_binding_name="", base_origin="https://omitted-tier.example/v1",
        allowed_hosts=("omitted-tier.example",),
    )
    monkeypatch.setitem(ps._PLATFORM_PROVIDERS, PROVIDER_ID, spec)
    for model_id, upstream in (
        (PRIMARY_MODEL, PRIMARY_UPSTREAM), (FALLBACK_MODEL, FALLBACK_UPSTREAM),
    ):
        monkeypatch.setitem(cat.CATALOG_BY_ID, model_id, replace(
            base, model_id=model_id, upstream_model=upstream,
            provider="Synthetic Provider", platform_provider_id=PROVIDER_ID,
            capabilities=frozenset({"chat", "free", "coding"}),
        ))
    monkeypatch.setattr(tier_fallback, "effective_tier_primaries", lambda: {"free": PRIMARY_MODEL})
    monkeypatch.setattr(tier_fallback, "effective_tier_fallback", lambda: {"free": (FALLBACK_MODEL,)})
    saved_mode = rcfg.provider_mode
    yield
    rcfg.provider_mode = saved_mode


def _value_error_code(exc) -> str:
    return getattr(exc, "code", "")


def test_validate_body_resolves_omitted_model_to_tier_primary():
    body = gw._validate_body({
        "messages": [{"role": "user", "content": "안녕"}],
        "business14": {"product_tier": "free"},
    })
    assert body["model"] == PRIMARY_MODEL
    assert body["requested_model_id"] is None
    assert body["business14"]["product_tier"] == "free"


def test_validate_body_keeps_explicit_model_and_requires_tier_when_omitted():
    explicit = gw._validate_body({
        "model": FALLBACK_MODEL,
        "messages": [{"role": "user", "content": "안녕"}],
        "business14": {"product_tier": "free"},
    })
    assert explicit["model"] == FALLBACK_MODEL
    assert "requested_model_id" not in explicit
    with pytest.raises(gw._InvalidBody):
        gw._validate_body({"messages": [{"role": "user", "content": "안녕"}]})


def test_validate_body_fails_closed_when_registry_has_no_tier_primary(monkeypatch):
    monkeypatch.setattr(tier_fallback, "effective_tier_primaries", lambda: {})
    with pytest.raises(gw._InvalidBody):
        gw._validate_body({
            "messages": [{"role": "user", "content": "안녕"}],
            "business14": {"product_tier": "free"},
        })


def _frames(text: str):
    return [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: ") and line[6:].strip() != "[DONE]"]


def test_mock_stream_preview_uses_tier_primary_and_roster():
    rcfg.provider_mode = "mock"
    with TestClient(create_app()) as client:
        response = client.post(STREAM_URL, json={
            "messages": [{"role": "user", "content": "안녕"}],
            "business14": {"product_tier": "free"},
            "stream": True,
        })
    assert response.status_code == 200, response.text
    metadata = _frames(response.text)[0]["business14"]
    assert metadata["selected_model"] == PRIMARY_MODEL
    assert metadata["fallback_allowed"] is True


def test_live_stream_preview_ledger_has_no_requested_model(monkeypatch):
    rcfg.provider_mode = "live"
    attempts = []
    records = []
    monkeypatch.setattr(stream_gateway, "_enqueue_ledger", records.append)

    async def fake_stream(**kwargs):
        attempts.append(kwargs["model_id"])
        yield StreamEvent(delta_content="답변", model=kwargs["upstream_model"])
        yield StreamEvent(done=True)

    monkeypatch.setattr(stream_gateway, "stream_platform_chat_completions", fake_stream)
    with TestClient(create_app()) as client:
        response = client.post(STREAM_URL, json={
            "messages": [{"role": "user", "content": "안녕"}],
            "business14": {"product_tier": "free"},
            "stream": True,
        })
    assert response.status_code == 200, response.text
    assert attempts == [PRIMARY_MODEL]
    assert records
    record = records[-1]
    assert record.requested_model_id is None
    assert record.selected_model_id == PRIMARY_MODEL
    assert record.outcome == "success"
