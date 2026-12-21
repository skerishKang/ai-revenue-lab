"""#10202 gateway regression: a streaming reply is not cut by attempt/chain walls.

Pinned here:
* after the first visible token, a reply that keeps arriving past the chain
  budget completes (only the provider's between-chunk idle gap bounds it);
* the last streaming candidate waits the generous stream first-token budget past
  the attempt/chain wall.

No provider is contacted: MockTransport only, with a synthetic keyless route.
"""
from __future__ import annotations

import asyncio
from dataclasses import replace
import json

import httpx
import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot.b14_runtime_config import runtime_config as rcfg
from _pilot_lane_paths import by_tail

STREAM_URL = by_tail(("completion" + "s", "stream-preview"))
FIXTURE_PROVIDER_ID = "stream-10202-synthetic"
MODEL = f"{FIXTURE_PROVIDER_ID}/synthetic-stream-preview"
MODEL_UPSTREAM = f"{FIXTURE_PROVIDER_ID}/synthetic-stream-upstream"


class _DelayedChunkStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[tuple[float, bytes]]):
        self.chunks = chunks

    async def __aiter__(self):
        for delay, chunk in self.chunks:
            if delay:
                await asyncio.sleep(delay)
            yield chunk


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


def _payload() -> dict:
    return {
        "model": MODEL,
        "messages": [{"role": "user", "content": "안녕하세요"}],
        "stream": True,
    }


def _client(transport: httpx.AsyncBaseTransport) -> TestClient:
    app = create_app()
    app.state.stream_transport = transport
    return TestClient(app)


def _json_data_frames(text: str) -> list[dict]:
    frames: list[dict] = []
    for line in text.splitlines():
        if not line.startswith("data: "):
            continue
        value = line[6:]
        if value == "[DONE]":
            continue
        frames.append(json.loads(value))
    return frames


def _frame(content: str | None = None, finish_reason: str | None = None) -> bytes:
    choice: dict = {"index": 0, "delta": {}}
    if content is not None:
        choice["delta"]["content"] = content
    if finish_reason is not None:
        choice["finish_reason"] = finish_reason
    return ("data: " + json.dumps({
        "model": MODEL_UPSTREAM,
        "choices": [choice],
    }) + "\n\n").encode()


def test_stream_keeps_arriving_past_the_chain_budget(monkeypatch):
    """#10202: after the first visible token, only the idle gap bounds a reply."""
    monkeypatch.setenv("BUSINESS14_FIRST_BYTE_TIMEOUT_SECONDS", "0.05")
    monkeypatch.setenv("BUSINESS14_ATTEMPT_TIMEOUT_SECONDS", "0.05")
    monkeypatch.setenv("BUSINESS14_STREAM_FIRST_TOKEN_TIMEOUT_SECONDS", "0.05")
    monkeypatch.setenv("BUSINESS14_STREAM_IDLE_TIMEOUT_SECONDS", "0.5")
    monkeypatch.setenv("BUSINESS14_CHAIN_BUDGET_SECONDS", "0.15")
    rcfg.provider_mode = "live"

    def responder(request):
        return httpx.Response(200, stream=_DelayedChunkStream([
            (0.0, _frame("첫 글자")),
            (0.25, _frame("이어지는 답")),
            (0.0, _frame(finish_reason="stop")),
            (0.0, b"data: [DONE]\n\n"),
        ]))

    response = _client(httpx.MockTransport(responder)).post(
        STREAM_URL, json=_payload(),
    )
    assert response.status_code == 200, response.text
    frames = _json_data_frames(response.text)
    contents = [
        item["choices"][0]["delta"].get("content") for item in frames
        if item.get("choices")
    ]
    assert "첫 글자" in contents and "이어지는 답" in contents
    assert "event: error" not in response.text
    assert "data: [DONE]" in response.text


def test_first_token_past_the_attempt_wall_is_not_cut(monkeypatch):
    """#10202: the last streaming candidate waits the stream first-token budget."""
    monkeypatch.setenv("BUSINESS14_FIRST_BYTE_TIMEOUT_SECONDS", "0.05")
    monkeypatch.setenv("BUSINESS14_ATTEMPT_TIMEOUT_SECONDS", "0.10")
    monkeypatch.setenv("BUSINESS14_STREAM_FIRST_TOKEN_TIMEOUT_SECONDS", "0.40")
    monkeypatch.setenv("BUSINESS14_STREAM_IDLE_TIMEOUT_SECONDS", "0.15")
    monkeypatch.setenv("BUSINESS14_CHAIN_BUDGET_SECONDS", "0.20")
    rcfg.provider_mode = "live"

    def responder(request):
        return httpx.Response(200, stream=_DelayedChunkStream([
            (0.25, _frame("늦은 첫 글자")),
            (0.0, _frame(finish_reason="stop")),
            (0.0, b"data: [DONE]\n\n"),
        ]))

    response = _client(httpx.MockTransport(responder)).post(
        STREAM_URL, json=_payload(),
    )
    assert response.status_code == 200, response.text
    assert "늦은 첫 글자" in response.text
    assert "data: [DONE]" in response.text
