import asyncio
import hashlib
import logging
import pytest

import httpx
from app import queue_store_proxy as proxy
from app.pc_correlation import run_hash, dispatch_id

SECRET = "queue-service-secret-value-261029"


def _client(status, payload):
    sent = []

    def handle(request):
        sent.append(request)
        return httpx.Response(status, json=payload)

    def factory(**options):
        return httpx.AsyncClient(transport=httpx.MockTransport(handle), **options)

    return proxy.QueueStoreClient(origin="https://queue.padiem.net", service_secret=SECRET,
                                  client_factory=factory), sent

RUN = "chat_pcq_" + "a" * 32
DISPATCH = "dsp_" + "b" * 32
MARKER = "DO_NOT_LOG_ARGUMENT_OR_SECRET"


def test_hash_is_stable_and_rejects_untrusted_values():
    assert run_hash(RUN) == hashlib.sha256(RUN.encode("ascii")).hexdigest()[:16]
    for value in (None, "usr_secret", RUN + "x", 123):
        assert run_hash(value) is None
    assert dispatch_id(DISPATCH) == DISPATCH
    assert dispatch_id(MARKER) is None


def test_queue_header_and_safe_success_log(caplog):
    caplog.set_level(logging.INFO)
    client, recorder = _client(200, {"ok": True, "result": {"dispatch_id": DISPATCH}})
    result = asyncio.run(client.call("create_oracle_mesh_dispatch", run_id=RUN, user_id=MARKER))
    assert result["dispatch_id"] == DISPATCH
    assert recorder[0].headers["X-Padiem-PC-Run-Hash"] == run_hash(RUN)
    assert "run_hash=" + run_hash(RUN) in caplog.text
    assert "dispatch_id=" + DISPATCH in caplog.text
    assert MARKER not in caplog.text and RUN not in caplog.text
    assert SECRET not in caplog.text


def test_queue_failure_keeps_hash_without_secret(caplog):
    caplog.set_level(logging.WARNING)
    client, recorder = _client(502, {"ok": False})
    with pytest.raises(proxy.QueueUnavailable):
        asyncio.run(client.call("create_oracle_mesh_dispatch", run_id=RUN, user_id=MARKER))
    assert recorder[0].headers["X-Padiem-PC-Run-Hash"] == run_hash(RUN)
    assert "run_hash=" + run_hash(RUN) in caplog.text
    assert "status=502" in caplog.text and "dispatch_id=none" in caplog.text
    assert MARKER not in caplog.text and SECRET not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("supplied", [RUN, None])
async def test_stream_uses_one_safe_run_id_for_staging_and_dispatch(monkeypatch, caplog, supplied):
    from _support import pc_http_boundary as h

    caplog.set_level(logging.INFO)
    app, bridge, store = h._wire(monkeypatch)
    response = await h._post(app, h.LIST_ONLY + " " + MARKER, pc_run_id=supplied)
    assert response.status_code == 200, response.text
    assert h.sse_frames(response.text)[-1][0] == "done"
    assert len(store.staged) == len(bridge.requests) == 1
    staged = store.staged[0]["run_id"]
    assert run_hash(staged) is not None
    assert bridge.requests[0]["session_id"] == staged
    if supplied is not None:
        assert staged == supplied
    assert MARKER not in caplog.text and staged not in caplog.text
