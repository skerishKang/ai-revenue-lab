"""#261226 - Chat command_status uses the queue wait only when the Engine asks.

No wait field keeps the immediate owner read. A wait field calls the queue's
waiting read, marks the answer with the wait header, and falls back to the plain
read on an old queue that refuses the method with 400. The status body itself
does not change shape.
"""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

import app.queue_store_proxy as proxy_module
from app import oracle_mesh_read_return_routes as routes
from app.queue_store_proxy import (
    QueueForwardingHistoryStore, QueueStoreClient, QueueUnavailable,
)

from _support.pc_read_dispatch import (
    OWNER, SUBJECT, RUN, SECRET, DEVICE, _state, _SignedRequest, _pending_read_row,
)

SECRET_QUEUE = "queue-service-secret-0123456789abcdef"
ORIGIN = "http://127.0.0.1:8830"


def _payload(**overrides):
    payload = {
        "subject_id": SUBJECT, "run_id": RUN, "dispatch_id": "dsp-read",
        "mode": "command_status",
    }
    payload.update(overrides)
    return payload


def _call(state, payload):
    response = asyncio.run(routes.oracle_mesh_engine_chat_files_call(
        _SignedRequest(state, payload),))
    return response


def _body(response):
    return json.loads(response.body)


def _readers(history, row):
    """Isolate target resolution from the public status reader."""
    calls = []

    async def private_reader(**kwargs):
        return dict(row)

    async def public_reader(**kwargs):
        calls.append(kwargs)
        return dict(row)

    history.get_pc_output_dispatch_for_owner = private_reader
    history.get_oracle_mesh_dispatch_for_owner = public_reader
    return calls


def test_command_status_without_wait_stays_the_immediate_read(monkeypatch):
    state = _state(monkeypatch)
    row = _pending_read_row()
    state.history_store.rows["dsp-read"] = row
    read_calls = _readers(state.history_store, row)

    async def waiter(**kwargs):
        raise AssertionError("wait must not be called without a wait field")

    state.history_store.wait_oracle_mesh_dispatch_for_owner = waiter
    response = _call(state, _payload())
    body = _body(response)
    assert response.status_code == 200, body
    assert read_calls == [{"user_id": OWNER, "dispatch_id": "dsp-read"}]
    assert response.headers.get("x-padiem-pc-wait-protocol") == "1"
    assert "x-padiem-pc-status-wait" not in response.headers
    assert set(body) == {"ok", "dispatch"}
    assert set(body["dispatch"]) == {
        "dispatch_id", "run_id", "kind", "state", "result_sha256",
        "termination", "exit_code", "file_path",
    }
    assert body["dispatch"]["state"] == "pending"


def test_command_status_with_wait_calls_the_waiting_read_and_keeps_the_body_shape(monkeypatch):
    state = _state(monkeypatch)
    row = _pending_read_row()
    read_calls = _readers(state.history_store, row)
    waited = []

    async def waiter(**kwargs):
        waited.append(kwargs)
        changed = dict(row)
        changed["state"] = "received"
        return changed

    state.history_store.wait_oracle_mesh_dispatch_for_owner = waiter
    response = _call(state, _payload(wait=2.5, seen_state="received"))
    body = _body(response)
    assert response.status_code == 200, body
    assert waited == [{
        "user_id": OWNER, "dispatch_id": "dsp-read", "wait": 2.5,
        "seen_state": "received",
    }]
    assert read_calls == []
    assert response.headers.get("x-padiem-pc-wait-protocol") == "1"
    assert response.headers.get("x-padiem-pc-status-wait") == "1"
    assert set(body) == {"ok", "dispatch"}
    assert set(body["dispatch"]) == {
        "dispatch_id", "run_id", "kind", "state", "result_sha256",
        "termination", "exit_code", "file_path",
    }
    assert body["dispatch"]["state"] == "received"


def test_wait_defaults_the_seen_state_to_pending(monkeypatch):
    state = _state(monkeypatch)
    row = _pending_read_row()
    _readers(state.history_store, row)
    waited = []

    async def waiter(**kwargs):
        waited.append(kwargs)
        return dict(row)

    state.history_store.wait_oracle_mesh_dispatch_for_owner = waiter
    response = _call(state, _payload(wait=1))
    assert response.status_code == 200, _body(response)
    assert waited[0]["seen_state"] == "pending"


def test_an_old_queue_400_falls_back_to_the_plain_read_without_the_wait_mark(monkeypatch):
    state = _state(monkeypatch)
    row = _pending_read_row()
    read_calls = _readers(state.history_store, row)
    waited = []

    async def waiter(**kwargs):
        waited.append(kwargs)
        raise QueueUnavailable("the queue refused the call", status_code=400)

    state.history_store.wait_oracle_mesh_dispatch_for_owner = waiter
    response = _call(state, _payload(wait=2))
    body = _body(response)
    assert response.status_code == 200, body
    assert len(waited) == 1
    assert read_calls == [{"user_id": OWNER, "dispatch_id": "dsp-read"}]
    assert response.headers.get("x-padiem-pc-wait-protocol") == "1"
    assert "x-padiem-pc-status-wait" not in response.headers
    assert body["dispatch"]["state"] == "pending"


def test_a_queue_failure_other_than_400_is_still_unavailable(monkeypatch):
    state = _state(monkeypatch)
    row = _pending_read_row()
    read_calls = _readers(state.history_store, row)

    async def waiter(**kwargs):
        raise QueueUnavailable("the queue refused the call", status_code=503)

    state.history_store.wait_oracle_mesh_dispatch_for_owner = waiter
    response = _call(state, _payload(wait=2))
    body = _body(response)
    assert response.status_code == 503
    assert body["error"]["code"] == "oracle_mesh_dispatch_unavailable"
    assert read_calls == []
    assert "x-padiem-pc-status-wait" not in response.headers


@pytest.mark.parametrize("overrides", [
    {"wait": 0}, {"wait": -1}, {"wait": True}, {"wait": "1"},
    {"wait": float("nan")}, {"wait": float("inf")},
    {"wait": 1, "seen_state": "unknown"},
    {"seen_state": "pending"},
])
def test_invalid_wait_fields_are_refused_before_any_read(monkeypatch, overrides):
    state = _state(monkeypatch)
    row = _pending_read_row()
    read_calls = _readers(state.history_store, row)

    async def waiter(**kwargs):
        raise AssertionError("invalid wait must not reach the queue")

    state.history_store.wait_oracle_mesh_dispatch_for_owner = waiter
    response = _call(state, _payload(**overrides))
    body = _body(response)
    assert response.status_code == 400, body
    assert body["error"]["code"] == "claw_engine_files_invalid_body"
    assert read_calls == []


def test_wait_is_only_accepted_on_command_status(monkeypatch):
    state = _state(monkeypatch)
    row = _pending_read_row()
    row["state"] = "done"
    read_calls = _readers(state.history_store, row)

    async def waiter(**kwargs):
        raise AssertionError("wait must not be accepted on result")

    state.history_store.wait_oracle_mesh_dispatch_for_owner = waiter
    response = _call(state, _payload(mode="result", wait=1))
    body = _body(response)
    assert response.status_code == 400, body
    assert body["error"]["code"] == "claw_engine_files_invalid_body"
    assert read_calls == []


def test_the_queue_client_keeps_a_waiting_call_on_its_own_unlimited_pool(monkeypatch):
    built = []
    requests = []
    real = httpx.AsyncClient

    def factory(*args, **kwargs):
        kwargs.pop("transport", None)

        def respond(request):
            requests.append(request)
            return httpx.Response(200, json={
                "ok": True, "result": {"state": "pending", "dispatch_id": "dsp-read"},
            })

        client = real(transport=httpx.MockTransport(respond), **kwargs)
        built.append((client, kwargs))
        return client

    monkeypatch.setattr(proxy_module.httpx, "AsyncClient", factory)
    client = QueueStoreClient(
        origin=ORIGIN, service_secret=SECRET_QUEUE,
        allow_loopback_http=True,
    )

    async def calls():
        history = QueueForwardingHistoryStore(object(), client)
        result = await history.wait_oracle_mesh_dispatch_for_owner(
            user_id="usr_" + "a" * 32, dispatch_id="dsp-read",
            wait=0.25, seen_state="pending")
        await client.call("load", node_id="n1")
        return result

    result = asyncio.run(calls())
    assert result["state"] == "pending"
    assert len(requests) == 2
    sent = json.loads(requests[0].content)
    assert sent["method"] == "wait_oracle_mesh_dispatch_for_owner"
    assert sent["arguments"]["wait"] == 0.25
    assert built[0][0].timeout == httpx.Timeout(proxy_module.QUEUE_TIMEOUT_SECONDS + 0.25, connect=3.0)
    assert built[0][1]["limits"] == httpx.Limits(max_connections=None, max_keepalive_connections=0)
    assert built[1][0].timeout == httpx.Timeout(proxy_module.QUEUE_TIMEOUT_SECONDS, connect=3.0)
    asyncio.run(client.aclose())
