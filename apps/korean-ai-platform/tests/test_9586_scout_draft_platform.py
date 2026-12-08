"""#9586 scout_draft contract: platform wire json_object field handling. Split from test_9586_scout_draft.py (#9347); test bodies unchanged.
"""
from __future__ import annotations

import asyncio
import json
import logging

import httpx
import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot import scout_draft as contract
from app.pilot.scout_draft import (
    InMemoryScoutCache,
    InMemoryScoutLedger,
    ScoutDraftService,
    ScoutModel,
    public_scout_context,
    validate_model_draft,
)
import app.pilot.scout_draft_runtime as scout_runtime
import app.pilot.tier_fallback as tier_fallback
from app.local_runtime import SCOUT_CLIENT_KEY_BINDING, credential_binding_names
from app.pilot.scout_draft_runtime import (
    SCOUT_STORE_PATH_ENV,
    FormalFreeScoutClient,
    SqliteScoutStore,
)
from app.pilot.router_core import RouteDecision

from _scout_draft_support import (  # noqa: E402
    FAKE_SECRET,
    GOOD,
    REQUEST,
    FakeModel,
    _FakeUpstreamError,
    _PLAT_SSE_OK,
    _capturing_handler,
    _collect_plat,
    _decision,
    _decision_with_provider,
    _empty_stream,
    _ok_stream,
    _patch_free_route,
    _plat_stream,
    _plat_wire,
    _typed_stream,
    real_request_scope,
    req,
    service_for,
)


def test_platform_stream_sends_json_object_when_requested(monkeypatch):
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, content=_PLAT_SSE_OK,
                              headers={"content-type": "text/event-stream"})

    events = asyncio.run(_collect_plat(_plat_stream(
        _plat_wire(monkeypatch, handler),
        response_format={"type": "json_object"},
    )))
    assert bodies[0]["response_format"] == {"type": "json_object"}
    assert any(event.delta_content == "ok" for event in events)


def test_platform_stream_omits_field_when_not_requested(monkeypatch):
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, content=_PLAT_SSE_OK,
                              headers={"content-type": "text/event-stream"})

    asyncio.run(_collect_plat(_plat_stream(_plat_wire(monkeypatch, handler))))
    assert "response_format" not in bodies[0]


def test_platform_stream_retries_without_field_when_endpoint_rejects_it(monkeypatch, caplog):
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        if len(bodies) == 1:
            return httpx.Response(
                400, content=b'{"error":"Unsupported parameter: response_format"}',
                headers={"content-type": "application/json"},
            )
        return httpx.Response(200, content=_PLAT_SSE_OK,
                              headers={"content-type": "text/event-stream"})

    with caplog.at_level(logging.WARNING):
        events = asyncio.run(_collect_plat(_plat_stream(
            _plat_wire(monkeypatch, handler),
            response_format={"type": "json_object"},
        )))
    assert len(bodies) == 2
    assert bodies[0]["response_format"] == {"type": "json_object"}
    assert "response_format" not in bodies[1]
    assert any(event.delta_content == "ok" for event in events)
    assert "response_format_rejected" in caplog.text


def test_platform_stream_rejects_non_json_object_format_before_network(monkeypatch):
    from app.pilot.errors import InvalidRequest

    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, content=_PLAT_SSE_OK,
                              headers={"content-type": "text/event-stream"})

    with pytest.raises(InvalidRequest):
        asyncio.run(_collect_plat(_plat_stream(
            _plat_wire(monkeypatch, handler),
            response_format={"type": "json_schema"},
        )))
    assert calls == []
