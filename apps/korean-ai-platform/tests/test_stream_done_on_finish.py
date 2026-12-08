"""A Provider row may opt into finish-chunk stream completion.

Some upstreams close the stream after the finish chunk without ever sending
the "[DONE]" sentinel. Only a Provider whose registry row sets
``stream_done_on_finish`` may treat that end as complete, and only after a
``finish_reason`` of "stop" with answer text already streamed. Every other
stream keeps requiring the sentinel exactly as before.
"""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from app.pilot import platform as plat
from app.pilot.errors import MalformedUpstreamResponse
from app.pilot.model_registry_file import ModelRegistryError, validate_registry
from app.pilot.platform_secrets import (
    CredentialSource,
    PlatformProviderSpec,
    register_platform_provider,
    unregister_platform_provider,
)
from app.pilot.upstream_answer_contract import UpstreamEmptyAnswer

PROVIDER_ID = "fixture-stream"
MODEL_ID = "fixture-stream/model-one"
UPSTREAM_MODEL = "model-one"
BINDING = "PADIEM_B14_CREDENTIAL_98"
ORIGIN = "https://provider.fixture.invalid/v1"
TIMEOUT = 10


def _spec(*, on_done_finish: bool) -> PlatformProviderSpec:
    return PlatformProviderSpec(
        provider_id=PROVIDER_ID,
        credential_source=CredentialSource.PLATFORM_SECRET,
        credential_binding_name=BINDING,
        base_origin=ORIGIN,
        allowed_hosts=("provider.fixture.invalid",),
        stream_done_on_finish=on_done_finish,
    )


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.setenv("B14_PROVIDER_MODE", "live")
    monkeypatch.setenv(BINDING, "fixture-secret-value")

    def install(*, on_done_finish: bool) -> None:
        register_platform_provider(_spec(on_done_finish=on_done_finish))

    yield install
    unregister_platform_provider(PROVIDER_ID)


def _args(transport):
    return dict(
        model_id=MODEL_ID,
        upstream_model=UPSTREAM_MODEL,
        provider="Fixture",
        platform_provider_id=PROVIDER_ID,
        messages=[{"role": "user", "content": "synthetic fixture"}],
        max_tokens=8,
        transport=transport,
    )


def _frame(content, finish):
    return {"choices": [{"delta": {"content": content}, "finish_reason": finish}]}


def _transport(frames) -> httpx.MockTransport:
    wire = "".join(
        "data: " + json.dumps(frame, ensure_ascii=False) + "\n\n" for frame in frames
    )
    return httpx.MockTransport(
        lambda req: httpx.Response(
            200, text=wire, headers={"content-type": "text/event-stream"}
        )
    )


async def _collect(transport):
    return [
        event
        async for event in plat.stream_platform_chat_completions(**_args(transport))
    ]


def test_spec_defaults_to_sentinel_required():
    spec = PlatformProviderSpec(
        provider_id=PROVIDER_ID,
        credential_source=CredentialSource.PLATFORM_SECRET,
        credential_binding_name=BINDING,
        base_origin=ORIGIN,
        allowed_hosts=("provider.fixture.invalid",),
    )
    assert spec.stream_done_on_finish is False


def _registry(option):
    return {
        "schema_version": 1,
        "comment": "synthetic fixture",
        "providers": {
            PROVIDER_ID: {
                "base_origin": ORIGIN,
                "allowed_hosts": ["provider.fixture.invalid"],
                "credential_source": "platform_secret",
                "credential_binding_name": BINDING,
                "enabled": True,
                "stream_done_on_finish": option,
            }
        },
        "models": [
            {
                "id": MODEL_ID,
                "provider_id": PROVIDER_ID,
                "upstream_model": UPSTREAM_MODEL,
                "display_name": "Fixture Model",
                "provider_name": "Fixture",
                "capabilities": ["chat"],
                "context_window": 0,
                "input_price_usd_per_1m": None,
                "output_price_usd_per_1m": None,
                "source": "https://provider.fixture.invalid/model",
                "source_checked_at": "2026-12-08",
                "enabled": True,
            }
        ],
        "groups": {"plus": [], "pro": [], "max": []},
    }


def test_registry_accepts_boolean_option():
    validate_registry(_registry(True))
    validate_registry(_registry(False))


@pytest.mark.parametrize("option", ["yes", 1, None])
def test_registry_rejects_non_boolean_option(option):
    with pytest.raises(ModelRegistryError):
        validate_registry(_registry(option))


@pytest.mark.asyncio
async def test_finish_stop_without_sentinel_completes_when_option_on(provider):
    provider(on_done_finish=True)
    transport = _transport([_frame("정상 응답", None), _frame(None, "stop")])
    events = await asyncio.wait_for(_collect(transport), timeout=TIMEOUT)
    assert any(event.delta_content == "정상 응답" for event in events)
    assert events[-1].done is True
    assert events[-1].finish_reason == "stop"


@pytest.mark.asyncio
async def test_finish_stop_without_sentinel_fails_when_option_off(provider):
    provider(on_done_finish=False)
    transport = _transport([_frame("정상 응답", None), _frame(None, "stop")])
    with pytest.raises(MalformedUpstreamResponse) as raised:
        await asyncio.wait_for(_collect(transport), timeout=TIMEOUT)
    assert raised.value.reason == "missing_done"


@pytest.mark.asyncio
async def test_disconnect_without_finish_fails_even_when_option_on(provider):
    provider(on_done_finish=True)
    transport = _transport([_frame("정상 응답", None)])
    with pytest.raises(MalformedUpstreamResponse) as raised:
        await asyncio.wait_for(_collect(transport), timeout=TIMEOUT)
    assert raised.value.reason == "missing_done"


@pytest.mark.asyncio
async def test_finish_length_without_sentinel_fails_when_option_on(provider):
    provider(on_done_finish=True)
    transport = _transport([_frame("정상 응답", None), _frame(None, "length")])
    with pytest.raises(MalformedUpstreamResponse) as raised:
        await asyncio.wait_for(_collect(transport), timeout=TIMEOUT)
    assert raised.value.reason == "missing_done"


@pytest.mark.asyncio
async def test_finish_stop_without_text_is_empty_answer_when_option_on(provider):
    provider(on_done_finish=True)
    transport = _transport([_frame(None, "stop")])
    with pytest.raises(UpstreamEmptyAnswer):
        await asyncio.wait_for(_collect(transport), timeout=TIMEOUT)
