"""The production store shape for one owner's PC command: the queue proxy around the D1 history store."""
from __future__ import annotations

import asyncio
import inspect
import json
import sqlite3
import time
from types import SimpleNamespace

from _support.migrated_db_template import apply_copied_migrations
from _support.pc_owner_crosscheck import active_owner_pairing
from app import oracle_mesh_dispatch as mesh_dispatch
from app import oracle_mesh_read_return_routes as return_routes
from app import oracle_mesh_result_routes as result_routes
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore
from app.queue_store_proxy import QueueForwardingHistoryStore

OWNER = "product-user-1"
ACCOUNT = "account-oracle-1"
WORKSPACE = "connector-ws-1"
TENANT_WS = "tenant-ws-1"
DEVICE = "device-oracle-1"
NODE = "wYx8HR9Ou4C96Ys63dY8lYktUiTPf7PwRM8lclcOvW3V4KTM1Auk@Dd2cdXxSOwp"
SECRET = "deployment-channel-secret-value-261226"


class _Bucket:
    """Private original storage used by the real store path."""

    def __init__(self):
        self.objects: dict[str, bytes] = {}

    async def put(self, key, payload, **_kwargs):
        self.objects[key] = bytes(payload)


class _SameStoreDoor:
    """Queue door that answers from the same real D1 store underneath."""

    def __init__(self, inner):
        self._inner = inner
        self.outputs = None  # the queue's own output store, for results too long to travel in one answer

    async def call(self, method, **arguments):
        if method == "create_oracle_mesh_dispatch" and "turn_bound" in arguments:
            # The real queue server consumes this Chat-turn flag; the inner D1
            # store keeps the same row without it.
            bound = arguments.pop("turn_bound")
            if type(bound) is not bool:
                raise TypeError("turn_bound must be a boolean")
        if method == "wait_oracle_mesh_dispatch_for_owner":
            return await self._wait(**arguments)
        if self.outputs is not None and method.endswith(("_pc_output", "_pc_output_parts")):
            answer = getattr(self.outputs, method)(**arguments)
            return await answer if inspect.isawaitable(answer) else answer
        return await getattr(self._inner, method)(**arguments)

    async def _wait(self, *, user_id, dispatch_id, wait, seen_state):
        """Like the queue: answer when the row leaves the state the asker has seen, or when the wait is over."""
        until = time.monotonic() + wait
        while True:
            row = await self._inner.get_oracle_mesh_dispatch_for_owner(user_id=user_id, dispatch_id=dispatch_id)
            if row is None or row["state"] != seen_state or time.monotonic() >= until:
                return row
            await asyncio.sleep(0.01)


def wrapped_store(connection):
    inner = D1HistoryStore(SqliteD1(connection), full_context_bucket=_Bucket())
    return QueueForwardingHistoryStore(inner, _SameStoreDoor(inner)), inner


def new_connection():
    connection = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
    connection.row_factory = sqlite3.Row
    apply_copied_migrations(connection)
    connection.execute("PRAGMA foreign_keys = OFF")
    connection.execute(
        "INSERT INTO users (id,auth_provider,provider_subject,email,created_at,updated_at) "
        "VALUES (?,'google',?,'owner@example.test','2026-01-01','2026-01-01')",
        (OWNER, "subject-" + OWNER),
    )
    return connection


class _Identity:
    async def resolve_connector_owner_scope(self, *, session_id):
        del session_id
        return {"account_ref": ACCOUNT, "workspace_ref": WORKSPACE}


class Request:
    def __init__(self, data, state, *, secret=None):
        self.app = SimpleNamespace(state=state)
        raw = json.dumps(data).encode("utf-8")
        self.headers = {"content-type": "application/json", "content-length": str(len(raw))}
        if secret is not None:
            self.headers[return_routes.ORACLE_MESH_CHANNEL_HEADER] = secret
        self._data = raw

    async def body(self):
        return self._data


async def _verified(request):
    del request
    return SimpleNamespace(session_id="session.canonical.owner.1"), None


async def _workspace(request, uid):
    del request, uid
    return TENANT_WS


def setup_auth(monkeypatch):
    monkeypatch.setattr(return_routes, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(result_routes, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(mesh_dispatch, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(return_routes, "_verified_owner_request", _verified)
    monkeypatch.setattr(mesh_dispatch, "_verified_owner_request", _verified)
    monkeypatch.setattr(return_routes, "_resolve_memory_workspace", _workspace)
    monkeypatch.setattr(mesh_dispatch, "_resolve_memory_workspace", _workspace)


def app_state(store):
    source = return_routes.build_oracle_mesh_return_source(
        [{
            "account_ref": ACCOUNT, "device_id": DEVICE, "node_ref": NODE,
            "root_ref": "meshcentral_private_trial",
            "path_relative": "meshcentral-padiem-trial.txt",
            "file_path": "C:/meshcentral-padiem-trial.txt",
            "command_exec": True,
        }],
        SECRET, return_routes.EXECUTION_MODE_MESH,
    )
    return SimpleNamespace(
        oracle_mesh_return_source=source,
        control_plane_identity_authority=_Identity(),
        history_store=store,
        pc_device_pairing_store=active_owner_pairing(OWNER, DEVICE),
        mcp_response_deadline=-1,
    )
