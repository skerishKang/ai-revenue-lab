"""#6954/#10087 contract: model-call identity and Chat metrics report stay one turn.

The real loopback binding carries the model call to the platform lane while the
collector identifies the turn; the Chat reporter then signs the start and
finish events with the same product, subject and session references.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json

import httpx

from app.cloudflare_transport import CloudflareB14ServiceBindingTransport
from app.local_runtime import (
    B14_PROOF_SECRET_ENV, LocalB14Binding, LocalRequest, LocalServiceResponse,
    _APPS_AI_CLIENT_APP,
)
from app.pc_work_metrics import (
    PcWorkMetricsCollector, set_pc_work_metrics, reset_pc_work_metrics,
)
from app.pc_work_metrics_reporter import ChatPcWorkMetricsReporter

PROOF = "synthetic-b14-proof-only-" + "x" * 32
IDENTITY = {"product": "chat", "subject_ref": "usr_contract_6954",
            "session_ref": "pcturn_" + "c" * 64}
CLIENT_APP = "synthetic-host-app"
CHAT_PATH = "/internal/chat/pc-turn-metrics"


class _ChatService:
    def __init__(self):
        self.requests = []

    async def fetch(self, request):
        self.requests.append(request)
        return LocalServiceResponse(b'{"ok":true}', status=200)


async def _model_call_and_chat_report_through_real_binding():
    captured = []

    def capture(request: httpx.Request) -> httpx.Response:
        captured.append({
            "url": str(request.url),
            "headers": {k.lower(): v for k, v in request.headers.items()},
            "body": request.content.decode("utf-8", "replace"),
        })
        return httpx.Response(200, json={"ok": True})

    binding = LocalB14Binding(
        "http://127.0.0.1:8789",
        values={B14_PROOF_SECRET_ENV: PROOF},
        client=httpx.AsyncClient(transport=httpx.MockTransport(capture)),
    )
    transport = CloudflareB14ServiceBindingTransport(
        binding=binding,
        request_factory=LocalRequest,
        proof_secret=PROOF,
    )
    chat = _ChatService()
    reporter = ChatPcWorkMetricsReporter(chat, LocalRequest, PROOF)

    collector = PcWorkMetricsCollector(IDENTITY["session_ref"])
    collector.ledger_identity = dict(IDENTITY)
    app_token = _APPS_AI_CLIENT_APP.set(CLIENT_APP)
    token = set_pc_work_metrics(collector)
    try:
        call_id = collector.model_start(messages=[{"role": "user", "content": "synthetic"}])
        collector.model_finish(call_id)
        request = httpx.Request(
            "POST", "https://b14.internal/api/pilot/v1/chat/completions",
            json={"model": "synthetic"},
        )
        response = await transport.handle_async_request(request)
        await response.aclose()
        assert await reporter.start(collector.ledger_identity) == "recorded"
        collector.finish("completed", "completed")
        assert await reporter({**IDENTITY, "metrics": collector.snapshot()}) == "recorded"
    finally:
        reset_pc_work_metrics(token)
        _APPS_AI_CLIENT_APP.reset(app_token)

    assert len(captured) == 1
    return captured[0], chat.requests


def test_model_call_and_chat_report_preserve_the_same_turn_identity(caplog):
    model_call, reports = asyncio.run(_model_call_and_chat_report_through_real_binding())

    # The loopback binding must not rebrand a request the collector already
    # identified: product stays the report's value, not "engine" (#6954).
    assert model_call["headers"]["x-padiem-product"] == IDENTITY["product"]
    assert model_call["headers"]["x-padiem-subject-ref"] == IDENTITY["subject_ref"]
    assert model_call["headers"]["x-padiem-session-ref"] == IDENTITY["session_ref"]
    assert model_call["headers"]["x-padiem-client-app"] == CLIENT_APP

    assert len(reports) == 2
    decoded = []
    for request in reports:
        assert request.url == "https://padiem-chat.internal" + CHAT_PATH
        headers = {key.lower(): value for key, value in request.headers.items()}
        body = request.body
        assert body
        stamp = headers["x-padiem-b14-time"].encode()
        expected = hmac.new(PROOF.encode(), stamp + b"." + body, hashlib.sha256).hexdigest()
        assert hmac.compare_digest(expected, headers["x-padiem-b14-proof"])
        decoded.append(json.loads(body))
    start, finish = decoded
    assert start["event"] == "start"
    assert finish["event"] == "complete"
    for event in (start, finish):
        assert event["product"] == IDENTITY["product"]
        assert event["subject_ref"] == IDENTITY["subject_ref"]
        assert event["session_ref"] == IDENTITY["session_ref"]
    assert finish["metrics"]["turn_id"] == IDENTITY["session_ref"]
    assert finish["metrics"]["calls"] == 0
    assert IDENTITY["subject_ref"] not in caplog.text
    assert IDENTITY["session_ref"] not in caplog.text
