"""A model with no conversation policy is asked for the same depth whole or streamed.

The completed lane speaks the compatible wire and the streamed lane tries the native wire first, so the
one default level has two spellings. No provider is reached: every request is caught before it leaves.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from app.pilot import catalog, google_provider, platform
from app.pilot.conversation_policy import tier_default_depth
from app.pilot.errors import PilotError

MODEL = "test-model-261226"


@pytest.fixture
def sent(monkeypatch):
    """[(URL, body)] of every request a lane tried to send for the one model."""
    requests = []

    async def catch(_client, _method, url, **options):
        requests.append((url, options["json"]))
        raise httpx.ConnectError("caught")

    async def no_secret(*_args, **_named):
        return None

    monkeypatch.setitem(catalog.CATALOG_BY_ID, MODEL, catalog.CatalogModel(
        model_id=MODEL, upstream_model="test-upstream", display_name="Test", provider="Test",
        provider_type="platform", input_price_usd_per_1m=0.1, output_price_usd_per_1m=0.1,
        platform_provider_id=google_provider.GOOGLE_PROVIDER_ID,
        reasoning_supported=True, reasoning_default="high", thought_summary_enabled=True))
    monkeypatch.setattr(platform, "_require_spec", lambda _provider_id: SimpleNamespace(
        provider_id=google_provider.GOOGLE_PROVIDER_ID, base_origin=google_provider.GOOGLE_BASE_ORIGIN,
        credential_binding_name="TEST_CREDENTIAL_BINDING"))
    monkeypatch.setattr(platform, "_provider_mode", lambda: "live")
    monkeypatch.setattr(platform, "_require_owner_allowed_live_model", lambda *_args: None)
    monkeypatch.setattr(platform, "_request_headers", lambda _spec, model_id=None: {"Authorization": "Bearer test"})
    monkeypatch.setattr("app.pilot.worker_env.load_request_secret", no_secret)
    monkeypatch.setattr(platform, "send_provider_request", catch)
    return requests


CALL = {"model_id": MODEL, "upstream_model": "test-upstream", "provider": "Test",
        "platform_provider_id": google_provider.GOOGLE_PROVIDER_ID,
        "messages": [{"role": "user", "content": "q"}]}


@pytest.mark.parametrize("grade", ["free", "plus", "pro", "max", "admin"])
def test_a_model_without_a_policy_takes_no_grade_depth(sent, grade):
    assert tier_default_depth(MODEL, grade) is None


def test_the_default_high_effort_goes_out_on_both_lanes(sent):
    async def streamed():
        async for _event in platform.stream_platform_chat_completions(**CALL, native_plain_first=True):
            pass

    with pytest.raises(PilotError):
        asyncio.run(platform.call_platform_chat_completions(**CALL))
    (url, body), = sent
    assert url.endswith("/chat/completions")
    assert body["reasoning_effort"] == "high"

    sent.clear()
    with pytest.raises(PilotError):
        asyncio.run(streamed())
    native, compatible = sent
    assert ":streamGenerateContent" in native[0]
    assert native[1]["generationConfig"] == {"thinkingConfig": {"thinkingLevel": "HIGH", "includeThoughts": True}}
    # The one retry of the same model speaks the completed lane's wire, at the same level.
    assert compatible[0] == url and compatible[1]["reasoning_effort"] == "high"
