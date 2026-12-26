"""Offline PC transport fixtures for authenticated Chat and the real Engine SDK."""
from __future__ import annotations

import json
from types import SimpleNamespace

from app.canonical_orchestration_bridge import CanonicalSubjectB62EngineOrchestrationBridge
from app.worker_config import P01_ENGINE_SERVICE_BINDING_NAME
from app.worker_orchestration import (
    ORCHESTRATION_ENABLED_ENV,
    build_orchestration_bridge,
)
from _support.pc_http_boundary import ORIGIN, _client

PRODUCT_USER = "usr_0123456789abcdef0123456789abcdef"
CANONICAL_SUBJECT = "subject:padiem:user:canonical-5484"
VALID_CALLER = "b54-p01-overlay-20260914-a1"
VALID_CREDENTIAL = "c" * 48
LIVE = SimpleNamespace(runtime_mode="b14")


def _env(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        ORCHESTRATION_ENABLED_ENV: "true",
        P01_ENGINE_SERVICE_BINDING_NAME: SimpleNamespace(name="engine-service"),
        "P01_ENGINE_CALLER_ID": VALID_CALLER,
        "P01_ENGINE_CREDENTIAL": VALID_CREDENTIAL,
    }
    values.update(overrides)
    return values


def _request_factory(url: str, **kwargs: object) -> object:  # pragma: no cover
    raise AssertionError("composition must not perform network transport")


class _Resolver:
    def __init__(self, subject: str = CANONICAL_SUBJECT) -> None:
        self.subject = subject
        self.calls: list[str] = []

    async def resolve_subject_id(self, *, product_user_id: str) -> str:
        self.calls.append(product_user_id)
        return self.subject


class _StreamTransport:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.closed = False

    async def request(self, **kwargs):
        raise AssertionError("stream must not fall back to buffered orchestration")

    async def stream_request(self, *, method, url, headers, body):
        from padiem_ai_engine_client import EngineStreamTransportResponse

        self.calls.append({"method": method, "url": url, "headers": headers, "body": body})
        event = {
            "event_id": "evt_1", "run_id": "run_1", "trace_id": "trace_1",
            "app_id": "padiem-chat", "kind": "run_started", "sequence": 1,
        }
        completed = {**event, "event_id": "evt_2", "kind": "run_completed", "sequence": 2}

        async def chunks():
            try:
                for kind, value in (
                    ("event", event),
                    ("event", completed),
                    ("orchestration", {
                        "events": [event, completed],
                        "execution": {"answer": "OK"},
                        "approval_pause": None,
                    }),
                ):
                    yield (json.dumps({"ok": True, kind: value}) + "\n").encode()
            finally:
                self.closed = True

        return EngineStreamTransportResponse(
            status=200, chunks=chunks(), headers={"content-type": "application/x-ndjson"},
        )


def _selected_stream_bridge(monkeypatch, *, with_resolver: bool):
    resolver = _Resolver() if with_resolver else None
    bridge = build_orchestration_bridge(
        _env(), settings=LIVE, db_binding=object(), request_factory=_request_factory,
        canonical_subject_resolver=resolver,
    )
    assert bridge is not None
    assert isinstance(bridge, CanonicalSubjectB62EngineOrchestrationBridge) is with_resolver
    transport = _StreamTransport()
    monkeypatch.setattr(bridge._client, "_transport", transport)
    return bridge, transport, resolver


async def post_stream(app, payload):
    async with _client(app) as client:
        return await client.post("/api/chat/stream", headers={"Origin": ORIGIN}, json=payload)
