"""#9315 - the queue answers which of one owner's dispatches are unfinished.

The Chat host's retention pass may not delete a connector conversation whose run
is unfinished, and only the queue has the rows that say so. This drives the
production store behind the real internal door on real SQLite statements: the
name is on the allowlist, the answer crosses the wire as plain JSON, and it
names ids only. No import from another test module; every call has a time bound.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
CHAT = ROOT.parents[1] / "apps" / "padiem-chat"
sys.path.insert(0, str(CHAT))
sys.path.insert(0, str(ROOT))

from app.history_mesh_in_flight import IN_FLIGHT_METHOD  # noqa: E402
from app.queue_store_proxy import QUEUE_DISPATCH_METHODS  # noqa: E402
from internal_store import (  # noqa: E402
    DISPATCH_METHODS, INTERNAL_STORE_PATH, QUEUE_SERVICE_SECRET_HEADER)
import schema  # noqa: E402
from service import create_app  # noqa: E402

SECRET = "queue-channel-secret-value-261202"
SERVICE_SECRET = "queue-service-secret-value-261202"
OWNER = "owner-a"
NONCE = hashlib.sha256(b"nonce").hexdigest()


class _Headers(dict):
    def get(self, key, default=None):
        return super().get(str(key).lower(), default)


class _Request:
    def __init__(self, state, wire):
        self.app = SimpleNamespace(state=state)
        body = json.dumps(wire).encode("utf-8")
        self.headers = _Headers({"content-type": "application/json",
                                 "content-length": str(len(body)),
                                 QUEUE_SERVICE_SECRET_HEADER.lower(): SERVICE_SECRET})
        self._body = body

    async def body(self):
        return self._body


def _queue():
    connection = sqlite3.connect(":memory:", isolation_level=None)
    connection.row_factory = sqlite3.Row
    schema.apply(connection)
    app = create_app(connection=connection, channel_secret=SECRET,
                     service_secret=SERVICE_SECRET, legacy_map_lane=False)
    handler = [route for route in app.routes
               if getattr(route, "path", None) == INTERNAL_STORE_PATH][0].endpoint
    return connection, handler, app.state


def _ask(handler, state, arguments, method=IN_FLIGHT_METHOD):
    response = asyncio.run(asyncio.wait_for(
        handler(_Request(state, {"method": method, "arguments": arguments})), 15))
    return response.status_code, json.loads(response.body)


def _from_now(seconds):
    if seconds is None:
        return None
    moment = datetime.now(timezone.utc) + timedelta(seconds=seconds)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _stage(connection, number, *, state="pending", handed_out=False, deadline=600, lease=None,
           user=OWNER):
    dispatch_id = "dsp_" + format(number, "032x")
    connection.execute(
        "INSERT INTO oracle_mesh_dispatch (dispatch_id, user_id, run_id, command_id, "
        "tool_request_ref, request_id, revision_ref, evidence_ref, request_fingerprint, "
        "account_ref, workspace_ref, device_id, binding_ref, node_ref, root_ref, "
        "path_relative, file_path, kind, command_text, state, expires_at, created_at, "
        "read_only, nonce_sha256, claimed_until) VALUES (" + ",".join("?" * 25) + ")",
        (dispatch_id, user, "run-%d" % number, "cmd-%d" % number, "tool-%d" % number,
         "req-%d" % number, "rev-%d" % number, "evid-%d" % number, "fingerprint-%d" % number,
         "acct-a", "ws-a", "device-a", "bind-a", "node-a", "C:", "a.txt", "C:/a.txt",
         "command", "echo secret-command-text", state, _from_now(deadline),
         _from_now(-86_400 * 2), 1, NONCE if handed_out else None, _from_now(lease)))
    return dispatch_id


def test_the_name_is_answered_on_both_sides_of_the_boundary():
    assert IN_FLIGHT_METHOD in DISPATCH_METHODS
    assert QUEUE_DISPATCH_METHODS == DISPATCH_METHODS


def test_the_queue_lists_what_it_still_offers_or_holds_and_nothing_it_gave_up_or_finished():
    connection, handler, state = _queue()
    try:
        waiting = _stage(connection, 1)
        held = _stage(connection, 2, handed_out=True, lease=30, deadline=-3600)
        _stage(connection, 3, handed_out=True, lease=-86_400, deadline=-86_400)
        _stage(connection, 4, state="done", handed_out=True, lease=-60)
        _stage(connection, 5, state="failed", handed_out=True, lease=-60)
        _stage(connection, 6, user="owner-b")

        status, body = _ask(handler, state, {"user_id": OWNER})

        assert status == 200 and body["ok"] is True
        assert body["result"] == {"complete": True, "dispatches": [
            {"run_id": "run-1", "dispatch_id": waiting},
            {"run_id": "run-2", "dispatch_id": held},
        ]}
        # Ids only: nothing a command carried crosses the door.
        assert "secret-command-text" not in json.dumps(body)
    finally:
        connection.close()


def test_an_owner_with_nothing_unfinished_gets_a_complete_empty_answer():
    connection, handler, state = _queue()
    try:
        _stage(connection, 1, state="done", handed_out=True, lease=-60)

        status, body = _ask(handler, state, {"user_id": OWNER})

        assert status == 200
        assert body["result"] == {"complete": True, "dispatches": []}
    finally:
        connection.close()


def test_the_read_changes_nothing():
    connection, handler, state = _queue()
    try:
        _stage(connection, 1)
        _stage(connection, 2, handed_out=True, lease=-86_400, deadline=-86_400)
        before = [tuple(row) for row in connection.execute(
            "SELECT * FROM oracle_mesh_dispatch ORDER BY dispatch_id")]

        _ask(handler, state, {"user_id": OWNER})

        assert [tuple(row) for row in connection.execute(
            "SELECT * FROM oracle_mesh_dispatch ORDER BY dispatch_id")] == before
    finally:
        connection.close()
