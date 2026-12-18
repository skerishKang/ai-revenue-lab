"""Chat PC metrics delivery: signing, deferred retries and non-blocking grace."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from types import SimpleNamespace

import httpx
import pytest

from app.byok_passthrough import credential_scope
from app.cloudflare_transport import CloudflareB14ServiceBindingTransport
from app.local_runtime import LocalServiceResponse
from app.pc_work_metrics import (
    PcWorkMetricsCollector, set_pc_work_metrics, reset_pc_work_metrics,
)
from app.pc_work_metrics_reporter import ChatPcWorkMetricsReporter

PROOF = "synthetic-b14-proof-only-" + "x" * 32
IDENTITY = {"product": "claw", "subject_ref": "usr_synthetic",
            "session_ref": "pcturn_" + "a" * 64}
CHAT_PATH = "/internal/chat/pc-turn-metrics"


def payload():
    # #6954: a real finished turn has at least one model call; a turn without
    # one never reaches the service at all (see the skip test below).
    collector = PcWorkMetricsCollector(IDENTITY["session_ref"])
    call_id = collector.model_start(messages=[{"role": "user", "content": "synthetic"}])
    collector.model_finish(call_id)
    collector.finish("completed", "completed")
    return {**IDENTITY, "metrics": collector.snapshot()}


class Service:
    def __init__(self, handler):
        self._handler = handler
        self.requests = []

    async def fetch(self, request):
        self.requests.append(request)
        result = self._handler(request)
        if asyncio.iscoroutine(result):
            result = await result
        return result


def _request(url, *, method, body, headers):
    request = SimpleNamespace(url=url, method=method, body=body, headers=headers)
    request.js_object = request
    return request


def _response(status=200, payload_obj=None):
    data = json.dumps({"ok": True} if payload_obj is None else payload_obj).encode()
    return LocalServiceResponse(data, status=status)


def _reporter(service, proof=PROOF):
    return ChatPcWorkMetricsReporter(service, _request, proof)


async def test_zero_model_call_turn_skips_service_and_journals_once(caplog):
    """#6954: an MCP pc_* turn has nothing to attach to, so the reporter must
    not open a request at all ? one journal line, nothing sent."""
    service = Service(lambda request: _response())
    reporter = _reporter(service)
    collector = PcWorkMetricsCollector(IDENTITY["session_ref"])  # no model_start
    collector.finish("completed", "completed")
    assert await reporter({**IDENTITY, "metrics": collector.snapshot()}) == "skipped_no_model_call"
    assert service.requests == []
    assert caplog.text.count("pc_work_metrics_delivery") == 1
    assert "pc_work_metrics_delivery status=skipped_no_model_call" in caplog.text


async def test_repeated_409_backs_off_in_order_and_finishes_inside_window(caplog, monkeypatch):
    """#6954: ledger_pending retries wait 0.25 -> 0.5 -> 1 -> 2 s instead of a
    fixed 50 ms, and the delivery window still ends the loop on time."""
    waits = []
    real_sleep = asyncio.sleep

    async def recorded_sleep(delay, *args, **kwargs):
        waits.append(delay)
        await real_sleep(delay)

    monkeypatch.setattr("app.pc_work_metrics_reporter.asyncio.sleep", recorded_sleep)
    attempts = 0

    def handle(request):
        nonlocal attempts
        attempts += 1
        return _response(409, {"error": {"code": "ledger_pending"}})

    reporter = _reporter(Service(handle))
    started = time.monotonic()
    assert await reporter(payload()) == "unavailable"
    elapsed = time.monotonic() - started
    assert waits[:4] == [0.25, 0.5, 1.0, 2.0]
    assert attempts == 5  # t=0, 0.25, 0.75, 1.75, 3.75 ? the next wait crosses the window
    assert elapsed < 5.5  # the 5 s window, not the loop, ends the delivery
    assert "pc_work_metrics_delivery status=unavailable" in caplog.text


async def test_first_try_success_delivers_once_without_retry(caplog):
    service = Service(lambda request: _response())
    reporter = _reporter(service)
    started = time.monotonic()
    assert await reporter(payload()) == "recorded"
    assert len(service.requests) == 1
    assert time.monotonic() - started < 0.2
    assert caplog.text.count("pc_work_metrics_delivery") == 0


async def test_pending_actual_ledger_row_is_retried_with_identical_summary():
    sent = []

    def handle(request):
        sent.append(request.body.encode("ascii"))
        if len(sent) == 1:
            return _response(409, {"error": {"code": "ledger_pending"}})
        return _response()

    reporter = _reporter(Service(handle))
    assert await reporter(payload()) == "recorded"
    assert len(sent) == 2 and sent[0] == sent[1]


@pytest.mark.parametrize("status,result", [(409, {"error": {"code": "conflict"}}),
                                           (403, {"error": {"code": "proof_required"}}),
                                           (200, []), (503, {"error": {"message": "PRIVATE_BODY"}})])
async def test_non_pending_failures_do_not_retry_or_leak(status, result, caplog):
    calls = []

    def handle(request):
        calls.append(request)
        return _response(status, result)

    reporter = _reporter(Service(handle))
    assert await reporter(payload()) in {"conflict", "unavailable"}
    assert len(calls) == 1
    assert "PRIVATE_BODY" not in caplog.text
    assert IDENTITY["subject_ref"] not in caplog.text


async def test_slow_telemetry_does_not_hold_completed_work_indefinitely():
    cancelled = []

    async def handle(request):
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    reporter = _reporter(Service(handle))
    reporter._delivery_seconds = 0.01
    assert await reporter(payload()) == "unavailable"
    assert cancelled == [True]


async def test_transport_exception_never_logs_raw_exception_or_payload(caplog):
    def handle(request):
        raise RuntimeError("PRIVATE_BODY " + PROOF)

    reporter = _reporter(Service(handle))
    assert await reporter(payload()) == "unavailable"
    assert "PRIVATE_BODY" not in caplog.text and PROOF not in caplog.text


def verify_proof(headers, body):
    headers = {key.lower(): value for key, value in headers.items()}
    stamp = headers["x-padiem-b14-time"]
    expected = hmac.new(PROOF.encode(), stamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    assert headers["x-padiem-b14-proof"] == expected


async def test_chat_report_signs_metrics_and_omits_byok_reference():
    service = Service(lambda request: _response())
    reporter = _reporter(service)
    collector = PcWorkMetricsCollector(IDENTITY["session_ref"])
    collector.ledger_identity = IDENTITY
    token = set_pc_work_metrics(collector)
    try:
        with credential_scope("PRIVATE_BYOK_REFERENCE"):
            assert await reporter(payload()) == "recorded"
            assert len(service.requests) == 1
            request = service.requests[0]
            assert request.url == "https://padiem-chat.internal" + CHAT_PATH
            assert request.headers["Content-Type"] == "application/json"
            body = request.body.encode("ascii")
            verify_proof(request.headers, body)
            decoded = json.loads(body)
            assert decoded["event"] == "complete"
            assert decoded["metrics"] == payload()["metrics"]
            assert "PRIVATE_BYOK_REFERENCE" not in request.body
    finally:
        reset_pc_work_metrics(token)


async def test_chat_start_is_a_signed_start_event_without_retry():
    service = Service(lambda request: _response(409, {"error": {"code": "ledger_pending"}}))
    reporter = _reporter(service)
    assert await reporter.start(IDENTITY) == "conflict"
    assert len(service.requests) == 1
    request = service.requests[0]
    assert request.url == "https://padiem-chat.internal" + CHAT_PATH
    body = request.body.encode("ascii")
    verify_proof(request.headers, body)
    assert json.loads(body) == {"event": "start", **IDENTITY}


def test_b14_transport_refuses_the_removed_pc_metrics_path():
    with pytest.raises(httpx.RequestError):
        CloudflareB14ServiceBindingTransport._validate_target(
            httpx.URL("https://b14.internal/api/pilot/v1/internal/pc-turn-metrics")
        )
