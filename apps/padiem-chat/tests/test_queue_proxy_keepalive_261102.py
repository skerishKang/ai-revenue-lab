"""#6617 — the queue lane (8797) reuses one client per event loop.

Same shape as #6614's identity fix: `QueueStoreClient.call()` built an
`httpx.AsyncClient` per call, so each queue call also paid a TCP+TLS handshake.
Only the client source changed — the call's stage tracing, logging, exception
classification, retry-free contract, timeout and secret header are untouched.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

import app.queue_store_proxy as proxy_module
from app.queue_store_proxy import QueueForwardingHistoryStore, QueueStoreClient, QueueUnavailable

SECRET = "queue-service-secret-0123456789abcdef"
ORIGIN = "http://127.0.0.1:8830"


def _client(factory=None) -> QueueStoreClient:
    return QueueStoreClient(origin=ORIGIN, service_secret=SECRET,
                            allow_loopback_http=True, client_factory=factory)


class _Recorder:
    def __init__(self) -> None:
        self.built: list = []
        self.requests: list[httpx.Request] = []

    def factory(self):
        real = httpx.AsyncClient

        def build(*args, **kwargs):
            kwargs.pop("transport", None)
            client = real(transport=httpx.MockTransport(self._respond), **kwargs)
            self.built.append(client)
            return client

        return build

    def _respond(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(
            200, json={"ok": True, "result": {"value": 1}},
            headers={"content-type": "application/json"})


def test_three_calls_build_one_client(monkeypatch):
    recorder = _Recorder()
    monkeypatch.setattr(proxy_module.httpx, "AsyncClient", recorder.factory())
    client = _client()

    async def three():
        return [await client.call("load", node_id="n1") for _ in range(3)]

    assert asyncio.run(three()) == [{"value": 1}] * 3
    assert len(recorder.requests) == 3
    assert len(recorder.built) == 1, len(recorder.built)
    # The queue service secret header is still on every call.
    assert all(r.headers["X-Padiem-Queue-Secret"] == SECRET for r in recorder.requests)
    asyncio.run(client.aclose())
    assert client._clients == {}


def test_a_second_loop_gets_its_own_client(monkeypatch):
    recorder = _Recorder()
    monkeypatch.setattr(proxy_module.httpx, "AsyncClient", recorder.factory())
    client = _client()

    asyncio.run(client.call("load", node_id="n1"))
    asyncio.run(client.call("load", node_id="n2"))

    assert len(recorder.built) == 2
    assert len(recorder.requests) == 2
    asyncio.run(client.aclose())


def test_close_then_next_call_reopens(monkeypatch):
    recorder = _Recorder()
    monkeypatch.setattr(proxy_module.httpx, "AsyncClient", recorder.factory())
    client = _client()

    asyncio.run(client.call("load", node_id="n1"))
    asyncio.run(client.aclose())
    asyncio.run(client.call("load", node_id="n1"))

    assert len(recorder.built) == 2
    asyncio.run(client.aclose())


def test_an_injected_factory_keeps_its_per_call_shape():
    """Tests and the Workers compat path inject a factory; nothing is pooled."""
    built: list = []

    def factory(**kwargs):
        client = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200, json={"ok": True, "result": {}},
                headers={"content-type": "application/json"})))
        built.append(client)
        return client

    client = _client(factory)
    asyncio.run(client.call("load", node_id="n1"))
    asyncio.run(client.call("load", node_id="n1"))

    assert len(built) == 2          # a factory is asked once per call, as before
    assert client._clients == {}    # and nothing is retained
    asyncio.run(client.aclose())


def test_a_refused_call_still_raises_the_same_bounded_error(monkeypatch):
    real = httpx.AsyncClient

    def factory(*args, **kwargs):
        kwargs.pop("transport", None)
        return real(transport=httpx.MockTransport(
            lambda request: httpx.Response(503, json={"ok": False})), **kwargs)

    monkeypatch.setattr(proxy_module.httpx, "AsyncClient", factory)
    client = _client()
    from app.queue_store_proxy import QueueUnavailable

    try:
        asyncio.run(client.call("load", node_id="n1"))
    except QueueUnavailable as exc:
        assert "queue refused the call" in str(exc)
    else:                                        # pragma: no cover - asserted above
        raise AssertionError("a 503 must stay QueueUnavailable")
    asyncio.run(client.aclose())


def test_only_finish_output_uses_the_twenty_second_client(monkeypatch):
    recorder = _Recorder()
    monkeypatch.setattr(proxy_module.httpx, "AsyncClient", recorder.factory())
    client = _client()

    async def calls():
        await client.call("load", node_id="n1")
        await client.call("finish_pc_output", upload_id="a" * 64)
        await client.call("load", node_id="n2")

    asyncio.run(calls())
    assert proxy_module.QUEUE_TIMEOUT_SECONDS == 8.0
    assert proxy_module.FINISH_PC_OUTPUT_TIMEOUT_SECONDS == 20.0
    assert len(recorder.built) == 2, "only the finish timeout gets another pooled client"
    assert recorder.built[0].timeout == httpx.Timeout(8.0, connect=3.0)
    assert recorder.built[1].timeout == httpx.Timeout(20.0, connect=3.0)
    asyncio.run(client.aclose())


def test_twelve_second_finish_returns_once_twenty_one_preserves_and_other_calls_stay_short(
        monkeypatch):
    """Scale 8/12/20/21 seconds to milliseconds so the boundary runs quickly."""
    monkeypatch.setattr(proxy_module, "FINISH_PC_OUTPUT_TIMEOUT_SECONDS", 0.020)
    owner = dict(user_id="fixture-user", subject_id="fixture-subject",
                 run_id="fixture-run", device_id="fixture-device")
    upload_id = "a" * 64
    ref = {"handle": upload_id, "size": 0, "head": "", "tail": "", "truncated": False}

    def make_client(delays):
        def factory(**options):
            timeout = options["timeout"].read

            async def respond(request):
                payload = json.loads((await request.aread()).decode("utf-8"))
                method = payload["method"]
                delay = delays.get(method, 0.0)
                if delay:
                    await asyncio.sleep(delay)
                    if delay > timeout:
                        raise httpx.ReadTimeout("fixture queue read timeout")
                result = ({"upload_id": upload_id, "offset": 0} if method == "begin_pc_output"
                          else ref if method == "finish_pc_output" else {"value": 1})
                return httpx.Response(200, json={"ok": True, "result": result})

            return httpx.AsyncClient(transport=httpx.MockTransport(respond), **options)

        return QueueStoreClient(
            origin=ORIGIN, service_secret=SECRET, allow_loopback_http=True,
            timeout_seconds=0.008, client_factory=factory)

    async def exercise():
        history = QueueForwardingHistoryStore(
            SimpleNamespace(), make_client({"finish_pc_output": 0.012}))
        assert await history.store_pc_output_parts(
            **owner, parts_at=lambda offset: (), size=0, sha256="0" * 64) == ref

        history = QueueForwardingHistoryStore(
            SimpleNamespace(), make_client({"finish_pc_output": 0.021}))
        assert await history.store_pc_output_parts(
            **owner, parts_at=lambda offset: (), size=0, sha256="0" * 64) == {
                "pending": True, "offset": 0, "size": 0, "upload_id": upload_id}

        with pytest.raises(QueueUnavailable):
            await make_client({"load": 0.012}).call("load", node_id="ordinary")

    asyncio.run(asyncio.wait_for(exercise(), timeout=2))
