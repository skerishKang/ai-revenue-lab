"""Server-only reads of the signed helper inbox (#9124), through the queue RPC."""
from __future__ import annotations

import asyncio
import base64
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sys

import httpx
import pytest

QUEUE = Path(__file__).resolve().parents[1]
CHAT = QUEUE.parents[1] / "apps" / "padiem-chat"
for root in (CHAT, QUEUE):
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

import schema  # noqa: E402
from app.d1_sqlite import connect  # noqa: E402
from app.history import _iso  # noqa: E402
from app.queue_store_proxy import QueueStoreClient  # noqa: E402
from service import create_app  # noqa: E402
from padiem_ai_core.pc_detached_page import parse_detached_output_page  # noqa: E402

OWNER = "usr_" + "a" * 32
OTHER = "usr_" + "b" * 32
JOB = "dsp_" + "e" * 32


@pytest.fixture
def lane(tmp_path):
    with closing(connect(str(tmp_path / "queue.db"))) as db:
        schema.apply(db)
        app = create_app(
            connection=db, channel_secret="fixture-mesh-channel-proof-9124",
            ownership_map=json.dumps([{"account_ref":"acct-a","device_id":"device-a","node_ref":"node-a","root_ref":"C:","path_relative":"p.txt","file_path":"C:/p.txt","command_exec":True}]), service_secret="fixture-queue-service-proof-9124",
            output_directory=str(tmp_path / "outputs"),
            public_base_url="https://chat.example.invalid", helper_report=True)
        now = datetime.now(timezone.utc)
        db.execute(
            "INSERT INTO oracle_mesh_dispatch (dispatch_id,user_id,run_id,command_id,"
            "tool_request_ref,request_id,revision_ref,evidence_ref,request_fingerprint,"
            "account_ref,workspace_ref,device_id,binding_ref,node_ref,root_ref,path_relative,"
            "file_path,kind,command_text,state,expires_at,created_at,user_mode,nonce_sha256)"
            " VALUES (" + ",".join("?" * 24) + ")",
            (JOB, OWNER, "run-a", "cmd-a", "tool-a", "req-a", "rev-a", "evid-a", "fp-a",
             "acct-a", "ws-a", "device-a", "bind-a", "node-a", "C:", "fixture", "fixture",
             "command", "fixture", "pending", _iso(now + timedelta(seconds=600)), _iso(now),
             1, "a" * 64))
        db.execute(
            "INSERT INTO queue_background_dispatch(dispatch_id,background,job_operation_json) VALUES(?,?,?)",
            (JOB, 1, json.dumps({"op": "shell", "detached": True})))
        client = QueueStoreClient(
            origin="https://queue.invalid", service_secret="fixture-queue-service-proof-9124",
            client_factory=lambda **options: httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), **options))
        yield db, app.state.pc_helper_report_store, client


def run(awaitable):
    return asyncio.run(asyncio.wait_for(awaitable, 5))


def report(store, seq, kind, data):
    result = run(store.accept_helper_report(
        dispatch_id=JOB, seq=seq, body_sha256=hashlib.sha256(data).hexdigest(),
        kind=kind, data=base64.b64encode(data).decode("ascii")))
    assert result["outcome"] == "accepted"


def read(client, *, owner=OWNER, offset=0, length=6):
    return run(client.call("read_helper_shell_page", user_id=owner, dispatch_id=JOB,
                           offset=offset, length=length))


def test_rpc_reads_only_committed_stdout_and_never_creates_a_dispatch(lane):
    db, store, client = lane
    assert read(client) is None
    report(store, 1, "stdout", b"abcdef")
    report(store, 2, "stderr", b"not part of live stdout")
    report(store, 3, "stdout", b"ghijkl")
    frame = read(client, offset=6)
    assert parse_detached_output_page(base64.b64decode(frame), 6) == (b"ghijkl", 12)
    assert parse_detached_output_page(base64.b64decode(read(client, offset=12)), 12) == (b"", 12)
    assert read(client, offset=13) is None
    assert read(client, owner=OTHER) is None
    assert db.execute("SELECT count(*) FROM oracle_mesh_dispatch").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM oracle_mesh_page_result").fetchone()[0] == 0


@pytest.mark.parametrize("change", ["terminal", "session", "not_detached", "disabled", "refused"])
def test_inbox_read_is_not_available_for_a_non_running_shell(lane, change):
    db, store, client = lane
    report(store, 1, "stdout", b"abcdef")
    if change == "terminal":
        db.execute("UPDATE oracle_mesh_dispatch SET state='done' WHERE dispatch_id=?", (JOB,))
    elif change in ("session", "not_detached"):
        op = {"op": "session"} if change == "session" else {"op": "shell", "detached": False}
        db.execute("UPDATE queue_background_dispatch SET job_operation_json=? WHERE dispatch_id=?",
                   (json.dumps(op), JOB))
    elif change == "disabled":
        store.enabled = False
    else:
        db.execute("UPDATE queue_helper_report_inbox SET refused='too_large' WHERE dispatch_id=?", (JOB,))
    assert read(client) is None
