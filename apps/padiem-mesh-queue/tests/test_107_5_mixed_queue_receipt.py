"""Mixed-version receipts through the signed queue handler."""
import asyncio
import hashlib
import json
from pathlib import Path
import sys

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "_support"))
from queue_result_attempt_support import (
    _attempts, _claim, _expire, _post, _sha, _wire, legacy_queue_transport, result_stack,
)

@pytest.mark.parametrize("result_stack", ["queue"], indirect=True)
@pytest.mark.parametrize("flag", [True, False])
@pytest.mark.parametrize("historical", [False, True])
def test_legacy_queue_refuses_without_pinning_then_new_queue_accepts_retry(result_stack, flag, historical):
    async def scenario():
        with result_stack() as system:
            dispatch_id = await _claim(system, kind="read")
            if historical:
                _expire(system, dispatch_id)
                assert await system.queue.claim_oracle_mesh_dispatch(
                    dispatch_id=dispatch_id, nonce_sha256=_sha("newer-attempt"))
                current = await _post(system, _wire(dispatch_id, "current", nonce="newer-attempt"))
                assert current.status_code == 200, current.json()
            wire = {**_wire(dispatch_id, "original"), "content_is_image": flag}
            before_dispatch = dict(system.db.execute(
                "SELECT * FROM oracle_mesh_dispatch WHERE dispatch_id=?", (dispatch_id,)).fetchone())
            before_attempts = _attempts(system)
            proxy = system.chat.state.history_store
            factory = proxy._client._client_factory
            async with legacy_queue_transport(system) as transport:
                proxy._client._client_factory = lambda **kw: httpx.AsyncClient(transport=transport, **kw)
                preview = await proxy._client.call(
                    "consume_oracle_mesh_dispatch", dispatch_id=dispatch_id,
                    nonce=wire["nonce"], node_ref=wire["node_ref"], inspect_result=True)
                assert preview["claim"] == "preview"
                response = await _post(system, wire)
                assert response.status_code == 503, response.json()
                assert dict(system.db.execute(
                    "SELECT * FROM oracle_mesh_dispatch WHERE dispatch_id=?", (dispatch_id,)).fetchone()) == before_dispatch
                assert _attempts(system) == before_attempts
            proxy._client._client_factory = factory
            accepted = await _post(system, wire)
            assert accepted.status_code == 200, accepted.json()
            assert accepted.json()["status"] == ("historical" if historical else "completed")
            attempt = next(a for a in _attempts(system) if a["nonce_sha256"] == _sha("attempt-one"))
            assert attempt["content_is_image"] == int(flag)
            assert (await _post(system, wire)).json()["receiptId"] == accepted.json()["receiptId"]
    asyncio.run(scenario())


@pytest.mark.parametrize("result_stack", ["queue"], indirect=True)
def test_legacy_queue_accepts_absent_flag_and_retry_after_upgrade(result_stack):
    async def scenario():
        with result_stack() as system:
            dispatch_id = await _claim(system, kind="read")
            wire = _wire(dispatch_id, "legacy output")
            proxy = system.chat.state.history_store
            factory = proxy._client._client_factory
            async with legacy_queue_transport(system) as transport:
                proxy._client._client_factory = lambda **kw: httpx.AsyncClient(transport=transport, **kw)
                response = await _post(system, wire)
                assert response.status_code == 200, response.json()
                [attempt] = _attempts(system)
                legacy = [wire["content_sha256"], wire["content_bytes"], "exited", 0, None]
                assert attempt["fingerprint"] == hashlib.sha256(
                    json.dumps(legacy, separators=(",", ":")).encode()).hexdigest()
                assert attempt["content_is_image"] is None
            proxy._client._client_factory = factory
            retry = await _post(system, wire)
            assert retry.status_code == 200, retry.json()
            assert retry.json()["receiptId"] == response.json()["receiptId"]
    asyncio.run(scenario())


@pytest.mark.parametrize("result_stack", ["queue"], indirect=True)
@pytest.mark.parametrize("flag", [True, False])
def test_downgrade_between_support_check_and_write_cannot_pin_old_backend(result_stack, flag):
    async def scenario():
        with result_stack() as system:
            dispatch_id = await _claim(system, kind="read")
            wire = {**_wire(dispatch_id, "value"), "content_is_image": flag}
            proxy = system.chat.state.history_store
            factory = proxy._client._client_factory
            seen = []
            async with legacy_queue_transport(system) as old:
                class Switch(httpx.AsyncBaseTransport):
                    async def handle_async_request(self, request):
                        method = json.loads((await request.aread()).decode())["method"]
                        seen.append(method)
                        if method == "consume_oracle_mesh_image_receipt":
                            return await old.handle_async_request(request)
                        async with factory() as client:
                            response = await client.send(request)
                            return httpx.Response(response.status_code, content=await response.aread())
                proxy._client._client_factory = lambda **kw: httpx.AsyncClient(transport=Switch(), **kw)
                response = await _post(system, wire)
                assert response.status_code == 503, response.json()
                assert "supports_oracle_mesh_image_receipts" in seen
                assert "consume_oracle_mesh_image_receipt" in seen
                assert _attempts(system) == []
                row = system.db.execute("SELECT state,result_sha256 FROM oracle_mesh_dispatch WHERE dispatch_id=?", (dispatch_id,)).fetchone()
                assert tuple(row) == ("pending", None)
            proxy._client._client_factory = factory
            assert (await _post(system, wire)).status_code == 200
    asyncio.run(scenario())
