"""#9632 (separate): a stream-preview refusal before any attempt is ledgered.

A requested model the catalog no longer declares used to vanish: the refusal
happened before the ledger draft existed, and the terminal recorder skipped
drafts with no attempts. The refusal now leaves one terminal row carrying
the requested model id and error_code=unsupported_model with attempt_count
0, so a client pinned to a removed model stays diagnosable from the ledger.

No provider is contacted: the model is rejected before dispatch.
"""
from __future__ import annotations

import pytest
import httpx
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot import stream_gateway
from app.pilot.b14_runtime_config import runtime_config as rcfg
from _pilot_lane_paths import by_tail
from _registry_values import a_provider_id, model_rows, require_owner_document

require_owner_document()

STREAM_URL = by_tail(("completion" + "s", "stream-preview"))
LIVE_DUMMY_KEY = "unit-live-key-abcdef1234567890"


@pytest.fixture(autouse=True)
def _live_mode(monkeypatch):
    monkeypatch.delenv("KILO_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("B14_PROVIDER_MODE", raising=False)
    saved_mode = rcfg.provider_mode
    saved_key = getattr(rcfg, "api_key", None)
    rcfg.provider_mode = "live"
    rcfg.api_key = LIVE_DUMMY_KEY
    yield
    rcfg.provider_mode = saved_mode
    if saved_key is None:
        try:
            delattr(rcfg, "api_key")
        except AttributeError:
            pass
    else:
        rcfg.api_key = saved_key


def _unregistered_model_id() -> str:
    provider = a_provider_id()
    installed = {row["id"] for row in model_rows()}
    model_id = f"{provider}/not-a-registered-model"
    suffix = 0
    while model_id in installed:
        suffix += 1
        model_id = f"{provider}/not-a-registered-model-{suffix}"
    return model_id


def test_unsupported_model_reject_leaves_a_terminal_ledger_row(monkeypatch):
    calls = 0
    records: list = []
    monkeypatch.setattr(stream_gateway, "_enqueue_ledger", records.append)

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, content=b"data: [DONE]\n\n")

    model_id = _unregistered_model_id()
    with TestClient(create_app()) as client:
        app = client.app
        app.state.stream_transport = httpx.MockTransport(handler)
        response = client.post(
            STREAM_URL,
            json={
                "model": model_id,
                "messages": [{"role": "user", "content": "synthetic offline fixture"}],
                "stream": True,
            },
        )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "unsupported_model"
    assert calls == 0
    assert len(records) == 1
    record = records[0]
    assert record.outcome == "error"
    assert record.error_code == "unsupported_model"
    assert record.requested_model_id == model_id
    assert record.attempt_count == 0
    assert list(record.attempts) == []


def test_unparseable_body_is_not_ledgered(monkeypatch):
    records: list = []
    monkeypatch.setattr(stream_gateway, "_enqueue_ledger", records.append)

    with TestClient(create_app()) as client:
        response = client.post(
            STREAM_URL,
            content=b"{not json",
            headers={"content-type": "application/json"},
        )

    assert response.status_code == 422
    assert records == []
