"""Both Engine compositions choose one reporter; the first actual call starts the turn."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import importlib
import json
import secrets
import sys
from types import SimpleNamespace
from urllib.parse import urlsplit

import httpx
import pytest

from app import cloudflare_transport

from app.local_runtime import (
    B14_PROOF_SECRET_ENV, B14_SECRET_DIR_ENV, LocalB14Binding,
    LocalByteStream, LocalRequest, LocalResponse, LocalServiceResponse, _EnvironmentMap,
)
from app.pc_work_metrics import current_pc_work_metrics
from app.pc_work_metrics_reporter import PC_WORK_METRICS_PATH


FLAG = "PADIEM_CHAT_PC_WORK_METRICS_ENABLED"
KEY = secrets.token_hex(32)


class Capture:
    def __init__(self):
        self.requests = []
        self.status = 200

    async def fetch(self, request):
        self.requests.append(request)
        return LocalServiceResponse(b'{"ok":true}', status=self.status)


@pytest.fixture(params=["worker", "worker_identity"])
def entry(monkeypatch, request):
    monkeypatch.setitem(sys.modules, "workers", SimpleNamespace(
        Request=LocalRequest, Response=LocalResponse, WorkerEntrypoint=object,
    ))
    for name in ("worker", "worker_identity"):
        monkeypatch.setitem(sys.modules, name, None)
        del sys.modules[name]
    return importlib.import_module(request.param)


async def compose(entry, flag, secret: str | None = KEY):
    b14, chat = Capture(), Capture()
    values: dict[str, str] = {}
    if secret is not None:
        values["PADIEM_B14_SERVICE_PROOF_SECRET"] = secret
    if flag is not None:
        values[FLAG] = flag
    env = _EnvironmentMap(values, {"B14_SERVICE": b14, "PADIEM_CHAT_SERVICE": chat})
    services = await entry._engine_services_for_env(env)
    return services.orchestration, b14, chat


async def measure(service, calls=2, on_start=None, dispatch=None):
    request = SimpleNamespace(subject_id="sub_" + "a" * 32, agent_plan=None,
                              execution_request=SimpleNamespace(session_id="synthetic-session"))
    collector = service._pc_work_metrics("b62-padiem-chat", request, {"pc_tools": {}})
    answer = SimpleNamespace(execution_result=SimpleNamespace(metadata=SimpleNamespace(status="completed")))

    async def run(_request):
        current = current_pc_work_metrics()
        for _ in range(calls):
            call = current.model_start(messages=[{"content": "synthetic-private-content"}])
            if dispatch is not None:
                await dispatch(call)
            current.model_finish(call)
        if on_start:
            await service.drain_pc_work_metrics()
            on_start()
        return answer

    async with asyncio.timeout(10):
        assert await service._run_pc_measured(SimpleNamespace(run=run), request, collector) is answer
        await service.drain_pc_work_metrics()


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", [None, "false", "true"])
async def test_model_dispatch_only_omits_pc_session_for_chat(entry, flag, monkeypatch):
    transports = []
    build = entry.build_b14_transport

    def capture_transport(**kwargs):
        transport = build(**kwargs)
        transports.append(transport)
        return transport

    monkeypatch.setattr(entry, "build_b14_transport", capture_transport)
    monkeypatch.setattr("app.stack_telemetry.active_request_id", lambda: "synthetic-request")
    service, b14, chat = await compose(entry, flag)
    transport, = transports
    paths = [
        cloudflare_transport.B14_CHAT_COMPLETIONS_PATH,
        cloudflare_transport.B14_STREAM_PREVIEW_PATH,
    ]

    async def receive(request):
        b14.requests.append(request)
        return LocalResponse(LocalByteStream(b'{"ok":true}'), status=200)

    async def dispatch(call):
        url = cloudflare_transport.B14_INTERNAL_ORIGIN + paths[call]
        request = httpx.Request("POST", url, json={"model": "test"})
        response = await transport.handle_async_request(request)
        assert response.status_code == 200
        assert await response.aread() == b'{"ok":true}'

    monkeypatch.setattr(b14, "fetch", receive)
    await measure(service, dispatch=dispatch)
    assert [urlsplit(r.url).path for r in b14.requests[:2]] == paths
    if flag == "true":
        assert len(b14.requests) == 2
        start, finish = [json.loads(r.body) for r in chat.requests]
        turn_id = start["session_ref"]
        assert turn_id == finish["session_ref"] == finish["metrics"]["turn_id"]
    else:
        assert not chat.requests
        report, = b14.requests[2:]
        assert urlsplit(report.url).path == PC_WORK_METRICS_PATH
        turn_id = json.loads(report.body)["session_ref"]
    assert turn_id.startswith("pcturn_")
    for model in b14.requests[:2]:
        assert json.loads(model.body) == {"model": "test"}
        assert model.headers.get("x-request-id") == "synthetic-request"
        assert model.headers.get("x-padiem-client-app") == "padiem-chat"
        assert model.headers.get("x-padiem-product") == "chat"
        assert model.headers.get("x-padiem-subject-ref") == "sub_" + "a" * 32
        assert model.headers.get("x-padiem-b14-proof")
        if flag == "true":
            assert "x-padiem-session-ref" not in model.headers
        else:
            assert model.headers.get("x-padiem-session-ref") == turn_id


def test_non_pc_session_keeps_generic_correlation(monkeypatch):
    collector = SimpleNamespace(
        ledger_identity={"product": "chat", "session_ref": "ordinary-session"},
        on_first_model_call=lambda _: None,
    )
    monkeypatch.setattr("app.pc_work_metrics.current_pc_work_metrics", lambda: collector)
    headers = cloudflare_transport._correlation_header()
    assert headers["X-Padiem-Session-Ref"] == "ordinary-session"
    assert headers["X-Padiem-Client-App"] == "padiem-chat"


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", [None, "false", "typo"])
async def test_disabled_preserves_one_legacy_report(entry, flag):
    service, b14, chat = await compose(entry, flag)
    await measure(service)
    assert not chat.requests
    request, = b14.requests
    assert urlsplit(request.url).path == PC_WORK_METRICS_PATH
    assert set(json.loads(request.body)) == {"product", "subject_ref", "session_ref", "metrics"}


@pytest.mark.asyncio
async def test_chat_gets_signed_start_before_return_and_one_final(entry):
    service, b14, chat = await compose(entry, "true")

    def before_return():
        start, = chat.requests
        assert json.loads(start.body)["event"] == "start"

    await measure(service, on_start=before_return)
    assert b14.requests == []
    start, finish = chat.requests
    for request in chat.requests:
        assert urlsplit(request.url).path == "/internal/chat/pc-turn-metrics"
        assert request.method == "POST"
        assert b"synthetic-private-content" not in request.body
        headers = dict(request.headers.items())
        stamp = headers["x-padiem-b14-time"].encode()
        proof = hmac.new(KEY.encode(), stamp + b"." + request.body, hashlib.sha256).hexdigest()
        assert hmac.compare_digest(proof, headers["x-padiem-b14-proof"])
    done = json.loads(finish.body)
    assert done.pop("event") == "complete"
    metrics = done.pop("metrics")
    assert metrics["model_calls"] == 2 and metrics["outcome"] == "completed"
    assert json.loads(start.body) == {"event": "start", **done}
    assert done["session_ref"] == metrics["turn_id"]


@pytest.mark.asyncio
async def test_no_calls_no_turn_and_no_fallback_on_chat_failure(entry):
    service, b14, chat = await compose(entry, "1")
    await measure(service, calls=0)
    assert not chat.requests and not b14.requests
    chat.status = 503
    await measure(service)
    assert len(chat.requests) == 2 and not b14.requests


@pytest.mark.asyncio
@pytest.mark.parametrize("direct", [False, True])
async def test_local_chat_signs_with_direct_secret_before_private_file(entry, tmp_path, direct):
    file_key = secrets.token_hex(32)
    path = tmp_path / B14_PROOF_SECRET_ENV
    path.write_text(file_key + "\n", encoding="utf-8")
    path.chmod(0o600)
    values = {FLAG: "true", B14_SECRET_DIR_ENV: str(tmp_path)}
    b14 = LocalB14Binding("http://127.0.0.1:1", values=values, client=object())
    if direct:
        values[B14_PROOF_SECRET_ENV] = KEY
    chat = Capture()
    env = _EnvironmentMap(values, {"B14_SERVICE": b14, "PADIEM_CHAT_SERVICE": chat})
    services = await entry._engine_services_for_env(env)
    await measure(services.orchestration)
    assert [json.loads(r.body)["event"] for r in chat.requests] == ["start", "complete"]
    expected_key = KEY if direct else file_key
    for request in chat.requests:
        stamp = request.headers.get("x-padiem-b14-time").encode()
        digest = hmac.new(expected_key.encode(), stamp + b"." + request.body, hashlib.sha256)
        assert hmac.compare_digest(digest.hexdigest(), request.headers.get("x-padiem-b14-proof"))


@pytest.mark.asyncio
async def test_enabled_without_signing_material_does_not_downgrade(entry):
    service, b14, chat = await compose(entry, "enabled", secret=None)
    await measure(service)
    assert not chat.requests and not b14.requests


@pytest.mark.asyncio
async def test_rejected_start_is_not_resigned_and_completion_retries_keep_the_proof(entry, monkeypatch):
    service, b14, chat = await compose(entry, "on")
    clock = iter(range(100000, 100010))
    monkeypatch.setattr("app.b14_service_proof.time", SimpleNamespace(time=lambda: next(clock)))
    seen = {"start": [], "complete": []}

    async def receive(request):
        event = json.loads(request.body)["event"]
        seen[event].append((request.body, request.headers.get("x-padiem-b14-time"),
                            request.headers.get("x-padiem-b14-proof")))
        if len(seen[event]) == 1:
            return LocalServiceResponse(b'{"error":{"code":"ledger_pending"}}', status=409)
        return LocalServiceResponse(b'{"ok":true}', status=200)

    chat.fetch = receive
    await measure(service)
    assert len(seen["start"]) == 1
    assert len(seen["complete"]) == 2
    assert all(seen["complete"][0]) and seen["complete"][0] == seen["complete"][1]
    assert not b14.requests


@pytest.mark.asyncio
async def test_start_delivery_racing_completion_retries_only_on_chat(entry):
    service, b14, chat = await compose(entry, "on")
    pending = asyncio.Event()
    started = asyncio.Event()

    async def receive(request):
        event = json.loads(request.body)["event"]
        chat.requests.append(event)
        if event == "start":
            await pending.wait()
            started.set()
        elif not started.is_set():
            pending.set()
            return LocalServiceResponse(b'{"error":{"code":"ledger_pending"}}', status=409)
        return LocalServiceResponse(b'{"ok":true}', status=200)

    chat.fetch = receive
    await measure(service)
    assert started.is_set() and chat.requests == ["start", "complete", "complete"]
    assert not b14.requests
