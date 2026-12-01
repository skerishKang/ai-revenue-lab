"""#9124 item 4 - fair hand-out order, and light reads that never wait for a PC's commands.

Uses the production QueueHistoryStore / D1HistoryStore on real SQLite statements and the
production PcOutputStore on real files. No imports from other test modules; every stored
row is self-contained and every wait has a bound.
"""
from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import sqlite3
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
CHAT = ROOT.parents[1] / "apps" / "padiem-chat"
sys.path.insert(0, str(CHAT))
sys.path.insert(0, str(ROOT))

from app.d1_sqlite import SqliteD1  # noqa: E402
from app.history import D1HistoryStore  # noqa: E402
from app.history_constants import ORACLE_MESH_READ_HEAD_START_SECONDS  # noqa: E402
from background_history import QueueHistoryStore  # noqa: E402
from pc_output_store import PcOutputStore  # noqa: E402
from schema import apply  # noqa: E402

STORES = [QueueHistoryStore, D1HistoryStore]


def _iso(moment):
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _store(store_class):
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.row_factory = sqlite3.Row
    apply(db)
    return db, store_class(SqliteD1(db))


def _stage(db, number, *, device="device-a", node="node-a", kind="command",
           read_only=False, seconds_ago=0.0, ttl_seconds=600):
    created = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
    dispatch_id = "dsp_" + format(number, "032x")
    db.execute(
        "INSERT INTO oracle_mesh_dispatch (dispatch_id, user_id, run_id, "
        "command_id, tool_request_ref, request_id, revision_ref, evidence_ref, "
        "request_fingerprint, account_ref, workspace_ref, device_id, binding_ref, "
        "node_ref, root_ref, path_relative, file_path, kind, command_text, state, "
        "expires_at, created_at, read_only) VALUES (" + ",".join("?" * 23) + ")",
        (dispatch_id, "owner-a", "run-" + str(number), "cmd-" + str(number),
         "tool-" + str(number), "req-" + str(number), "rev-" + str(number),
         "evid-" + str(number), "fingerprint-" + str(number),
         "acct-a", "ws-a", device, "bind-a", node, "C:", "file.txt",
         "C:/file.txt", kind, "echo sample" if kind == "command" else None,
         "pending", _iso(created + timedelta(seconds=ttl_seconds)), _iso(created),
         int(read_only)),
    )
    return dispatch_id


def _next(store, **options):
    row = asyncio.run(store.oldest_pending_oracle_mesh_dispatch(**options))
    return None if row is None else row["dispatch_id"]


@pytest.mark.parametrize("store_class", STORES)
def test_a_run_of_search_pages_cannot_hold_an_earlier_command_back(store_class):
    db, store = _store(store_class)
    try:
        command = _stage(db, 1, device="pc-a", node="node-a", seconds_ago=60)
        for round_number in range(2, 12):
            page = _stage(db, round_number, device="pc-a", node="node-a",
                          kind="command", read_only=True)
            # Each round a fresh search page arrives, the way a long search keeps
            # asking for its next page. The older command is still handed out first.
            assert _next(store) == command
            assert _next(store, short_only=True) != command  # short workers never take it
            assert page
        assert asyncio.run(store.claim_oracle_mesh_dispatch(
            dispatch_id=command, nonce_sha256="command-claim"))
        assert _next(store) is not None
    finally:
        db.close()


@pytest.mark.parametrize("store_class", STORES)
def test_a_pc_that_waited_long_is_served_before_reads_of_other_pcs(store_class):
    db, store = _store(store_class)
    try:
        waiting = _stage(db, 1, device="pc-slow", node="node-slow", seconds_ago=30)
        for number in range(2, 8):
            _stage(db, number, device="pc-busy", node="node-busy", kind="read", read_only=True)
            assert _next(store) == waiting
    finally:
        db.close()


@pytest.mark.parametrize("store_class", STORES)
def test_a_read_still_goes_first_while_it_is_within_its_head_start(store_class):
    db, store = _store(store_class)
    try:
        command = _stage(db, 1, device="pc-a", node="node-a",
                         seconds_ago=ORACLE_MESH_READ_HEAD_START_SECONDS / 2)
        read = _stage(db, 2, device="pc-b", node="node-b", kind="read", read_only=True)
        page = _stage(db, 3, device="pc-b", node="node-b", kind="command", read_only=True)
        assert _next(store) == read
        assert asyncio.run(store.claim_oracle_mesh_dispatch(
            dispatch_id=read, nonce_sha256="read-claim"))
        assert _next(store) == page
        assert asyncio.run(store.claim_oracle_mesh_dispatch(
            dispatch_id=page, nonce_sha256="page-claim"))
        assert _next(store) == command
    finally:
        db.close()


@pytest.mark.parametrize("store_class", STORES)
def test_the_file_channel_read_is_claimed_beside_a_command_holding_the_console(store_class):
    db, store = _store(store_class)
    try:
        running = _stage(db, 1, device="pc-a", node="node-a")
        assert asyncio.run(store.claim_oracle_mesh_dispatch(
            dispatch_id=running, nonce_sha256="running-command"))
        waiting = _stage(db, 2, device="pc-a", node="node-a")
        read = _stage(db, 3, device="pc-a", node="node-a", kind="read", read_only=True)
        # The second command waits for the console; the read does not.
        assert _next(store) == read
        assert not asyncio.run(store.claim_oracle_mesh_dispatch(
            dispatch_id=waiting, nonce_sha256="waiting-command"))
        assert asyncio.run(store.claim_oracle_mesh_dispatch(
            dispatch_id=read, nonce_sha256="independent-read"))
    finally:
        db.close()


def test_stored_output_reads_finish_while_the_pcs_commands_are_claimed_and_queued(tmp_path):
    async def run():
        db, store = _store(QueueHistoryStore)
        try:
            running = _stage(db, 1, device="pc-a", node="node-a")
            assert await store.claim_oracle_mesh_dispatch(
                dispatch_id=running, nonce_sha256="running-command")
            _stage(db, 2, device="pc-a", node="node-a")  # queued behind it
            owner = dict(user_id="usr", subject_id="sub", run_id="run-out", device_id="pc-a")
            outputs = PcOutputStore(tmp_path, history_store=store)
            data = ("first line\n" + "x" * 5000 + "\nlast line").encode("utf-8")
            sha = hashlib.sha256(data).hexdigest()
            begun = await outputs.begin_pc_output(**owner, source="job", size=len(data), sha256=sha)
            await outputs.append_pc_output(
                **owner, upload_id=begun["upload_id"], offset=0,
                data=base64.b64encode(data).decode("ascii"))
            ref = await outputs.finish_pc_output(**owner, upload_id=begun["upload_id"])
            # The queue's database is mid-write for the whole read, as it is while a
            # claim is being handed out; a stored read never touches it.
            db.execute("BEGIN IMMEDIATE")
            try:
                page = await asyncio.wait_for(
                    outputs.read_pc_output(**owner, handle=ref["handle"], offset=0, length=65_536), 5)
                found = await asyncio.wait_for(
                    outputs.search_pc_output(**owner, handle=ref["handle"], query="last line"), 5)
            finally:
                db.execute("ROLLBACK")
            assert page["content"].encode("utf-8") == data[:page["next_offset"]]
            assert found["hits"] and found["hits"][0]["offset"] == data.index(b"last line")
        finally:
            db.close()

    asyncio.run(asyncio.wait_for(run(), 30))
