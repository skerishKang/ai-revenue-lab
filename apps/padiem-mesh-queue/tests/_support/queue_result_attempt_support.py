"""Shared fixture and helpers for authenticated mesh result attempts."""
from __future__ import annotations

import atexit
from contextlib import closing, contextmanager
import functools
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace

import httpx
import pytest
from starlette.applications import Starlette
from starlette.routing import Route

QUEUE_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(QUEUE_ROOT))

import schema
from internal_store import INTERNAL_STORE_PATH, make_internal_handler
from service import create_app, store_resolvers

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


def legacy_queue_transport(system):
    """Serve the pre-image wire contract through the real signed handler and store."""
    class LegacyOwnerView:
        async def get_oracle_mesh_dispatch_for_owner(self, **kwargs):
            row = await system.queue.get_oracle_mesh_dispatch_for_owner(**kwargs)
            if row is None:
                return None
            return {key: value for key, value in row.items() if key != "content_is_image"}

    # Fix the old surface explicitly; HEAD after a commit is not an old queue.
    resolvers = store_resolvers()
    resolvers.pop("supports_oracle_mesh_image_receipts")
    resolvers.pop("consume_oracle_mesh_image_receipt")
    owner_view = LegacyOwnerView()
    resolvers["get_oracle_mesh_dispatch_for_owner"] = lambda _state: owner_view
    handler = make_internal_handler(state=system.queue_state, service_secret=QUEUE_PROOF, resolvers=resolvers)
    app = Starlette(routes=[Route(INTERNAL_STORE_PATH, handler, methods=["POST"])])
    return httpx.ASGITransport(app=app)


@functools.lru_cache(maxsize=1)
def _seed_databases():
    """Build the schema and the two test users once for every result_stack test."""
    root = Path(tempfile.mkdtemp(prefix="mesh-result-seed-"))
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    chat_db = connect(str(root / "chat.db"))
    try:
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
    finally:
        chat_db.close()
    with closing(connect(str(root / "queue.db"))) as queue_db:
        schema.apply(queue_db)
    return root


@pytest.fixture(params=["queue", "direct"])
def result_stack(tmp_path, request):
    @contextmanager
    def stack():
        chat_file, queue_file = tmp_path / "chat.db", tmp_path / "queue.db"
        new = not chat_file.exists()
        if new:
            seed = _seed_databases()
            shutil.copyfile(seed / "chat.db", chat_file)
            shutil.copyfile(seed / "queue.db", queue_file)
        with closing(connect(str(chat_file))) as chat_db, closing(connect(str(queue_file))) as queue_db:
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
                history=history, bucket=bucket, queue_state=queue.state,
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
