"""One, and only one, durable result per authenticated claim attempt."""
from __future__ import annotations

import asyncio
from contextlib import closing, contextmanager
import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import httpx
import pytest
from starlette.applications import Starlette
from starlette.routing import Route

QUEUE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(QUEUE_ROOT))

import schema
from service import create_app

from app.d1_sqlite import SqliteD1, connect
from app.history import D1HistoryStore
from app.local_r2 import LocalDiskR2
from app.oracle_mesh_contract import ORACLE_MESH_CHANNEL_HEADER, ORACLE_MESH_READ_RESULT_PATH
from app.oracle_mesh_result_routes import oracle_mesh_read_result
from app.queue_store_proxy import QueueForwardingHistoryStore, QueueStoreClient

OWNER = "usr_" + "1" * 32
CONV = "chat_" + "2" * 32
RUN = "run_" + "3" * 32
NODE = "node//receipt-device"
PROOF = "fixture-channel-proof"
QUEUE_PROOF = "fixture-internal-proof"
NOW = "2026-01-01T00:00:00Z"
FUTURE = "2099-01-01T00:00:00Z"


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


@pytest.fixture(params=["queue", "direct"])
def result_stack(tmp_path, request):
    @contextmanager
    def stack():
        chat_file, queue_file = tmp_path / "chat.db", tmp_path / "queue.db"
        new = not chat_file.exists()
        with closing(connect(str(chat_file))) as chat_db, closing(connect(str(queue_file))) as queue_db:
            if new:
                migrations = QUEUE_ROOT.parent / "padiem-chat" / "migrations"
                for migration in sorted(migrations.glob("*.sql")):
                    chat_db.executescript(migration.read_text(encoding="utf-8"))
                chat_db.execute(
                    "INSERT INTO users (id,auth_provider,provider_subject,email,created_at,updated_at) "
                    "VALUES (?, 'google', ?, 'test@example.invalid', ?, ?)", (OWNER, OWNER, NOW, NOW),
                )
                chat_db.execute(
                    "INSERT INTO conversations (id,user_id,title,created_at,updated_at) "
                    "VALUES (?, ?, 'Test', ?, ?)", (CONV, OWNER, NOW, NOW),
                )
            schema.apply(queue_db)
            queue = create_app(
                connection=queue_db, channel_secret=PROOF, service_secret=QUEUE_PROOF,
                output_directory=str(tmp_path / "outputs"), ownership_map=json.dumps([{
                    "account_ref": OWNER, "device_id": NODE, "node_ref": NODE,
                    "root_ref": "root", "path_relative": "fixture.txt",
                    "file_path": "C:/fixture/fixture.txt", "command_exec": True,
                }]),
            )
            client = QueueStoreClient(
                origin="https://queue.invalid", service_secret=QUEUE_PROOF,
                client_factory=lambda **kwargs: httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=queue), **kwargs),
            )
            bucket = LocalDiskR2(tmp_path / "originals")
            history = D1HistoryStore(SqliteD1(chat_db), full_context_bucket=bucket)
            chat = Starlette(routes=[Route(ORACLE_MESH_READ_RESULT_PATH, oracle_mesh_read_result, methods=["POST"])])
            chat.state.oracle_mesh_return_source = queue.state.oracle_mesh_return_source
            if request.param == "queue":
                chat.state.history_store = QueueForwardingHistoryStore(history, client)
                authority, dispatch_db = queue.state.history_store, queue_db
            else:
                chat.state.history_store = history
                authority, dispatch_db = history, chat_db
            yield SimpleNamespace(
                chat=chat, chat_db=chat_db, queue=authority, db=dispatch_db,
                history=history, bucket=bucket,
            )
    return stack


async def _claim(system, *, kind="command", nonce="attempt-one"):
    await system.history.record_claw_run(
        OWNER, RUN, "test", "terminal", "Test", "running", conversation_id=CONV,
    )
    row = await system.queue.create_oracle_mesh_dispatch(
        user_id=OWNER, run_id=RUN, command_id="cmd-1", request_id="request-1",
        tool_request_ref="tool-1", revision_ref="revision-1", evidence_ref=None,
        request_fingerprint="fixture-request", account_ref=OWNER, workspace_ref="workspace",
        device_id=NODE, binding_ref=None, node_ref=NODE, root_ref="root",
        path_relative="fixture.txt", file_path="C:/fixture/fixture.txt", expires_at=FUTURE,
        kind=kind, command_text="Write-Output 'command result'" if kind == "command" else None,
    )
    dispatch_id = row["dispatch_id"]
    assert await system.queue.claim_oracle_mesh_dispatch(dispatch_id=dispatch_id, nonce_sha256=_sha(nonce))
    return dispatch_id


def _expire(system, dispatch_id):
    system.db.execute("UPDATE oracle_mesh_dispatch SET claimed_until=? WHERE dispatch_id=?", (NOW, dispatch_id))


def _wire(dispatch_id, text, *, nonce="attempt-one"):
    return {
        "dispatch_id": dispatch_id, "nonce": nonce, "node_ref": NODE, "termination": "exited", "exit_code": 0,
        "content_utf8": text, "content_bytes": len(text.encode()), "content_sha256": _sha(text),
    }


async def _post(system, wire, *, proof=PROOF):
    async with httpx.AsyncClient(
        base_url="https://chat.invalid", transport=httpx.ASGITransport(app=system.chat),
    ) as client:
        return await client.post(ORACLE_MESH_READ_RESULT_PATH, headers={ORACLE_MESH_CHANNEL_HEADER: proof}, json=wire)


def _messages(system):
    return [row[0] for row in system.chat_db.execute(
        "SELECT content FROM messages WHERE conversation_id=? ORDER BY sequence_number", (CONV,),
    )]


def _attempts(system):
    return [dict(row) for row in system.db.execute(
        "SELECT * FROM oracle_mesh_result_attempts WHERE receipt_ref IS NOT NULL ORDER BY receipt_ref",
    )]


def _job(system, dispatch_id):
    row = system.db.execute(
        "SELECT state, termination, result_sha256, nonce_sha256 FROM oracle_mesh_dispatch WHERE dispatch_id=?",
        (dispatch_id,),
    ).fetchone()
    return tuple(row)


def test_expired_mutating_claim_recovers_after_restart_and_replay_is_inert(result_stack):
    async def scenario():
        async with asyncio.timeout(10):
            with result_stack() as before:
                dispatch_id = await _claim(before)
                _expire(before, dispatch_id)
                assert await before.queue.settle_unredeliverable_oracle_mesh_claims() == 1
                assert _job(before, dispatch_id)[:3] == ("failed", "no_reply", None)
                assert not await before.queue.claim_oracle_mesh_dispatch(
                    dispatch_id=dispatch_id, nonce_sha256=_sha("should-never-run-again"),
                )
            wire = _wire(dispatch_id, "genuine late output")
            with result_stack() as restarted:
                accepted = await _post(restarted, wire)
                assert accepted.status_code == 200, accepted.json()
                receipt = accepted.json()["receiptId"]
                assert accepted.json()["appended"] is True
                [attempt] = _attempts(restarted)
                assert attempt["finished_at"] and attempt["nonce_sha256"] == _sha("attempt-one")
                assert attempt["receipt_ref"] == receipt and attempt["disposition"] == "current"
                assert _job(restarted, dispatch_id)[:3] == ("done", "exited", _sha("genuine late output"))
            with result_stack() as restarted:
                replay = await _post(restarted, wire)
                assert replay.status_code == 200 and replay.json()["receiptId"] == receipt
                assert replay.json()["appended"] is False
                [message] = _messages(restarted)
                assert "genuine late output" in message
                [attempt] = _attempts(restarted)
                original = await restarted.history.read_oracle_mesh_original(
                    user_id=OWNER, dispatch_id=dispatch_id, conversation_id=CONV,
                    message_id=attempt["original_message_id"], attempt_ref=receipt,
                )
                assert original == (b"genuine late output", _sha("genuine late output"))
    asyncio.run(scenario())


@pytest.mark.parametrize("old_attempt", ["superseded", "cancelled", "cancel-acknowledged"])
def test_superseded_or_cancelled_output_is_retained_without_replacing_current(result_stack, old_attempt):
    cancelled = old_attempt != "superseded"
    async def scenario():
        async with asyncio.timeout(10):
            with result_stack() as system:
                dispatch_id = await _claim(system, kind="command" if cancelled else "read")
                if cancelled:
                    assert await system.queue.cancel_oracle_mesh_dispatches_for_run(user_id=OWNER, run_id=RUN) == 1
                    if old_attempt == "cancel-acknowledged":
                        cancelled_wire = {**_wire(dispatch_id, ""), "termination": "cancelled", "exit_code": None}
                        ack = await _post(system, cancelled_wire)
                        assert ack.status_code == 200, ack.json()
                        duplicate = await _post(system, cancelled_wire)
                        assert duplicate.json()["receiptId"] == ack.json()["receiptId"]
                else:
                    _expire(system, dispatch_id)
                    assert await system.queue.claim_oracle_mesh_dispatch(
                        dispatch_id=dispatch_id, nonce_sha256=_sha("newer-attempt"),
                    )
                    current = await _post(system, _wire(dispatch_id, "new result", nonce="newer-attempt"))
                    assert current.status_code == 200, current.json()
                before = _messages(system)
                old = await _post(system, _wire(dispatch_id, "original attempt result"))
                assert old.status_code == 200, old.json()
                assert old.json()["status"] == "historical" and old.json()["appended"] is False
                replay = await _post(system, _wire(dispatch_id, "original attempt result"))
                assert replay.json()["receiptId"] == old.json()["receiptId"]
                historical = next(row for row in _attempts(system) if row["disposition"] == "history")
                for owner, expected in ((OWNER, (b"original attempt result", _sha("original attempt result"))),
                                        ("other-owner", None)):
                    original = await system.history.read_oracle_mesh_original(
                        user_id=owner, dispatch_id=dispatch_id, conversation_id=CONV,
                        message_id=historical["original_message_id"], attempt_ref=historical["receipt_ref"],
                    )
                    assert original == expected
                if cancelled:
                    current_hash = _sha("") if old_attempt == "cancel-acknowledged" else None
                    assert _job(system, dispatch_id)[:3] == ("failed", "cancelled", current_hash)
                    assert _messages(system) == before
                else:
                    assert _job(system, dispatch_id) == ("done", "exited", _sha("new result"), _sha("newer-attempt"))
                    [message] = _messages(system)
                    assert "new result" in message and "original attempt result" not in message
    asyncio.run(scenario())


def test_wrong_channel_node_digest_and_conflicting_replay_are_refused(result_stack):
    async def scenario():
        async with asyncio.timeout(10):
            with result_stack() as system:
                dispatch_id = await _claim(system)
                wire = _wire(dispatch_id, "verified data")
                assert (await _post(system, wire, proof="wrong-channel")).status_code == 403
                assert (await _post(system, {**wire, "node_ref": "node//other"})).status_code == 409
                assert (await _post(system, {**wire, "node_ref": None})).status_code == 400
                assert (await _post(system, {**wire, "nonce": "wrong-nonce"})).status_code == 409
                assert (await _post(system, {**wire, "content_utf8": "tampered data"})).status_code == 400
                assert _attempts(system) == [] and _messages(system) == []
                result = await _post(system, wire)
                assert result.status_code == 200, result.json()
                conflict = await _post(system, _wire(dispatch_id, "different authentic envelope"))
                assert conflict.status_code == 409
                assert conflict.json()["error"]["code"] == "oracle_mesh_result_fingerprint_mismatch"
                assert len(_attempts(system)) == len(_messages(system)) == 1
    asyncio.run(scenario())


@pytest.mark.parametrize("operation", ["original", "original-false", "append", "append-false",
                                       "finish-raises", "finish-false"])
def test_failed_storage_never_acknowledges_and_restart_can_finish(result_stack, monkeypatch, operation):
    async def scenario():
        async with asyncio.timeout(10):
            with result_stack() as system:
                dispatch_id = await _claim(system)
                wire = _wire(dispatch_id, "keep this output")
                async def fail(*_args, **_kwargs):
                    raise OSError("injected storage failure")

                async def refused(*_args, **_kwargs):
                    return False

                with monkeypatch.context() as patch:
                    if operation.startswith("original"):
                        patch.setattr(system.bucket, "put", refused if operation.endswith("-false") else fail)
                    elif operation.startswith("append"):
                        patch.setattr(system.history, "append_local_task_result",
                                      refused if operation.endswith("-false") else fail)
                    else:
                        patch.setattr(system.queue, "finish_oracle_mesh_dispatch",
                                      fail if operation == "finish-raises" else refused)
                    failure = await _post(system, wire)
                assert failure.status_code == 503, failure.json()
                assert not failure.json().get("ok")
                [attempt] = _attempts(system)
                assert attempt["finished_at"] is None
                assert len(_messages(system)) == int(operation.startswith("finish"))
            with result_stack() as restarted:
                # Simulate a process crash that did not park the received row.
                restarted.db.execute(
                    "UPDATE oracle_mesh_dispatch SET state='received' WHERE dispatch_id=?", (dispatch_id,),
                )
                delivered = await _post(restarted, wire)
                assert delivered.status_code == 200, delivered.json()
                assert delivered.json()["receiptId"] == attempt["receipt_ref"]
                assert _job(restarted, dispatch_id)[0] == "done"
                assert len(_messages(restarted)) == 1
    asyncio.run(scenario())


def test_concurrent_deliveries_share_one_receipt_and_one_message(result_stack):
    async def scenario():
        async with asyncio.timeout(10):
            with result_stack() as system:
                dispatch_id = await _claim(system)
                wire = _wire(dispatch_id, "concurrent result")
                left, right = await asyncio.gather(_post(system, wire), _post(system, wire))
                assert (left.status_code, right.status_code) == (200, 200)
                assert left.json()["receiptId"] == right.json()["receiptId"]
                assert len(_attempts(system)) == len(_messages(system)) == 1
    asyncio.run(scenario())


def test_cancel_ack_with_output_remains_current_and_replay_safe(result_stack):
    async def scenario():
        async with asyncio.timeout(10):
            with result_stack() as system:
                dispatch_id = await _claim(system)
                assert await system.queue.cancel_oracle_mesh_dispatches_for_run(
                    user_id=OWNER, run_id=RUN,
                ) == 1
                output = "STOP-TEST-01\r\nSTOP-TEST-02\r\n"
                wire = {**_wire(dispatch_id, output), "termination": "cancelled", "exit_code": None}
                result = await _post(system, wire)
                assert result.status_code == 200, result.json()
                receipt = result.json()["receiptId"]
                [attempt] = _attempts(system)
                assert attempt["disposition"] == "current"
                assert attempt["receipt_kind"] == "cancel_ack"
                assert _job(system, dispatch_id)[:3] == ("failed", "cancelled", _sha(output))
                original = await system.history.read_oracle_mesh_original(
                    user_id=OWNER, dispatch_id=dispatch_id, conversation_id=CONV,
                    message_id=attempt["original_message_id"], attempt_ref=receipt,
                )
                assert original == (output.encode(), _sha(output))
                replay = await _post(system, wire)
                assert replay.status_code == 200 and replay.json()["receiptId"] == receipt
                assert len(_attempts(system)) == 1
    asyncio.run(scenario())
