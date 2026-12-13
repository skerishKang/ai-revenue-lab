"""Mixed revision Chat/queue receipt interoperability against the actual HEAD queue."""
import asyncio
import contextlib
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "_support"))
from queue_result_attempt_support import (
    OWNER, PROOF, QUEUE_PROOF, _attempts, _claim, _expire, _post, _sha, _wire, result_stack,
)

ROOT = Path(__file__).resolve().parents[3]

# Separate interpreter: both queue and its imported Chat storage are the unmodified
# HEAD tree, not a fake implementation of what the old queue might do.
OLD_QUEUE = r'''
import asyncio, contextlib, json, sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path[:0] = [str(root / "apps/padiem-mesh-queue"), str(root / "apps/padiem-chat")]
import httpx
from app.d1_sqlite import connect
from service import create_app
with contextlib.redirect_stdout(sys.stderr):
    app = create_app(connection=connect(sys.argv[2]), channel_secret=sys.argv[3],
                     service_secret=sys.argv[4], output_directory=sys.argv[5], ownership_map=json.dumps([{
                         "account_ref": "usr_" + "1" * 32, "device_id": "node//receipt-device",
                         "node_ref": "node//receipt-device", "root_ref": "root", "path_relative": "fixture.txt",
                         "file_path": "C:/fixture/fixture.txt", "command_exec": True}]))
async def request(item):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://queue.invalid") as client:
        response = await client.post(item["path"], headers=item["headers"], content=item["body"].encode())
        return {"status": response.status_code, "body": response.text}
for line in sys.stdin:
    try:
        with contextlib.redirect_stdout(sys.stderr):
            result = asyncio.run(request(json.loads(line)))
        print(json.dumps(result), flush=True)
    except Exception as exc:
        print(json.dumps({"exception": repr(exc)}), flush=True)
'''


@contextlib.contextmanager
def old_queue(tmp_path, database):
    snapshot = tmp_path / "head"
    snapshot.mkdir()
    archive = subprocess.check_output([
        "git", "archive", "HEAD", "apps/padiem-chat/app", "apps/padiem-mesh-queue",
    ], cwd=ROOT)
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(snapshot, filter="data")
    proc = subprocess.Popen(
        [sys.executable, "-u", "-c", OLD_QUEUE, str(snapshot), str(database), PROOF, QUEUE_PROOF,
         str(tmp_path / "old-outputs")],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=None, text=True, encoding="utf-8",
    )
    try:
        class Transport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request):
                body = await request.aread()
                proc.stdin.write(json.dumps({"path": request.url.path, "headers": dict(request.headers),
                                             "body": body.decode()}) + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
                assert line, "HEAD queue process exited"
                result = json.loads(line)
                assert "exception" not in result, result
                return httpx.Response(result["status"], content=result["body"].encode())
        yield Transport()
    finally:
        proc.stdin.close()
        proc.wait(timeout=10)


@pytest.mark.parametrize("result_stack", ["queue"], indirect=True)
@pytest.mark.parametrize("flag", [True, False])
@pytest.mark.parametrize("historical", [False, True])
def test_head_queue_refuses_without_pinning_then_new_queue_accepts_retry(result_stack, tmp_path, flag, historical):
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
            with old_queue(tmp_path, tmp_path / "queue.db") as transport:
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
def test_head_queue_accepts_legacy_absent_flag_and_retry_after_upgrade(result_stack, tmp_path):
    async def scenario():
        with result_stack() as system:
            dispatch_id = await _claim(system, kind="read")
            wire = _wire(dispatch_id, "legacy output")
            proxy = system.chat.state.history_store
            factory = proxy._client._client_factory
            with old_queue(tmp_path, tmp_path / "queue.db") as transport:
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
def test_downgrade_between_support_check_and_write_cannot_pin_old_backend(result_stack, tmp_path, flag):
    async def scenario():
        with result_stack() as system:
            dispatch_id = await _claim(system, kind="read")
            wire = {**_wire(dispatch_id, "value"), "content_is_image": flag}
            proxy = system.chat.state.history_store
            factory = proxy._client._client_factory
            seen = []
            with old_queue(tmp_path, tmp_path / "queue.db") as old:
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
