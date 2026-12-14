"""#9918: a cancel capability dies with the dispatch, not merely with the HMAC key.

The executor poll and cancel read are real ASGI routes backed by the shared
SQLite/D1 repository fixture. The helper case exercises the real helper response
projection, but does not pretend to exercise the signed helper-door/queue RPC.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from _support.mesh_dispatch import _dispatch_kwargs, fixture
from app.oracle_mesh_contract import (
    ORACLE_MESH_CHANNEL_HEADER, ORACLE_MESH_READ_CANCEL_POLL_PATH,
    ORACLE_MESH_READ_POLL_PATH,
)
from app.oracle_mesh_poll import oracle_mesh_read_cancel_poll, oracle_mesh_read_poll
from app.oracle_mesh_source import OracleMeshReturnSource
from app.pc_helper_jobs import _answer

SECRET = "9918-test-only-channel-secret"
BASE = "https://chat.invalid"
NOT_FOUND = {"ok": False, "error": {"code": "not_found"}}


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture
def world(tmp_path):
    store, _ = fixture(tmp_path)
    source = OracleMeshReturnSource([{
        "account_ref": "acc", "device_id": "dev", "node_ref": "node",
        "root_ref": "root", "path_relative": "file.txt", "file_path": "C:/file.txt",
        "command_exec": True,
    }], SECRET, "mesh")
    app = Starlette(routes=[
        Route(ORACLE_MESH_READ_POLL_PATH, oracle_mesh_read_poll, methods=["POST"]),
        Route(ORACLE_MESH_READ_CANCEL_POLL_PATH, oracle_mesh_read_cancel_poll, methods=["POST"]),
    ])
    app.state.history_store = store
    app.state.oracle_mesh_return_source = source
    app.state.settings = SimpleNamespace(public_base_url=BASE)
    for run_id in ("run-original-1", "run-other"):
        _run(store.record_claw_run(
            user_id="usr_owner_4139", run_id=run_id, channel="web",
            action="pc_files_query", title="fixture", status="pending",
            conversation_id="chat_" + "c" * 32, workspace_id="ws-1",
        ))
    row = _run(store.create_oracle_mesh_dispatch(**_dispatch_kwargs(user_mode=True)))
    with TestClient(app) as client:
        poll = client.post(ORACLE_MESH_READ_POLL_PATH, json={},
                           headers={ORACLE_MESH_CHANNEL_HEADER: SECRET})
        assert poll.status_code == 200, poll.text
        dispatch = poll.json()["dispatch"]
        assert dispatch and dispatch["dispatch_id"] == row["dispatch_id"]
        assert dispatch["cancel_poll_url"] == BASE + ORACLE_MESH_READ_CANCEL_POLL_PATH
        assert dispatch["cancel_token"] and dispatch["cancel_token"] != SECRET
        yield SimpleNamespace(store=store, client=client, dispatch=dispatch)


def _token(world, issuer):
    dispatch = world.dispatch
    if issuer == "executor":
        return dispatch["cancel_token"]
    # The job is a queue-shaped fixture; _answer is the real helper response
    # serializer and receives the token actually issued by the executor poll.
    response = _answer({"outcome": "taken", "server_time": 1, "job": {
        "dispatch_id": dispatch["dispatch_id"], "attempt": 1, "lease_until": 1,
        "kind": "command", "command_text": "hostname.exe", "operation": None,
        "read_only": False, "expires_at": dispatch["expires_at"],
        "cancel_poll_url": dispatch["cancel_poll_url"],
        "cancel_token": dispatch["cancel_token"],
    }}, cancel_opt_in=True)
    assert response.status_code == 200
    return json.loads(response.body)["job"]["cancel_token"]


def _read(world, token, dispatch_id=None):
    return world.client.post(ORACLE_MESH_READ_CANCEL_POLL_PATH, json={
        "dispatch_id": dispatch_id or world.dispatch["dispatch_id"], "token": token,
    })


def _set_row(world, *, state, expiry="2099-01-01T00:00:00Z"):
    _run(world.store._run(
        "UPDATE oracle_mesh_dispatch SET state=?, expires_at=? WHERE dispatch_id=?",
        state, expiry, world.dispatch["dispatch_id"],
    ))
    row = _run(world.store._first(
        "SELECT state, expires_at FROM oracle_mesh_dispatch WHERE dispatch_id=?",
        world.dispatch["dispatch_id"],
    ))
    assert row == {"state": state, "expires_at": expiry}


@pytest.mark.parametrize("issuer", ["executor", "helper_projection"])
def test_issued_capability_reads_active_stop_and_rejects_cross_job(world, issuer):
    token = _token(world, issuer)
    response = _read(world, token)
    assert response.status_code == 200 and response.json() == {"ok": True, "cancelled": False}
    assert _run(world.store.cancel_oracle_mesh_dispatches_for_run(
        user_id="usr_owner_4139", run_id="run-original-1")) == 1
    response = _read(world, token)
    assert response.status_code == 200 and response.json() == {"ok": True, "cancelled": True}
    other = _run(world.store.create_oracle_mesh_dispatch(**_dispatch_kwargs(run_id="run-other")))
    response = _read(world, token, other["dispatch_id"])
    assert response.status_code == 404 and response.json() == NOT_FOUND


@pytest.mark.parametrize("issuer", ["executor", "helper_projection"])
@pytest.mark.parametrize("state,expiry", [
    ("done", "2099-01-01T00:00:00Z"),
    ("failed", "2099-01-01T00:00:00Z"),
    ("received", "2099-01-01T00:00:00Z"),
    ("store_failed", "2099-01-01T00:00:00Z"),
    ("pending", "2000-01-01T00:00:00Z"),
], ids=["done", "failed", "received", "store_failed", "expired_pending"])
def test_issued_capability_is_denied_after_lifecycle_ends(world, issuer, state, expiry):
    token = _token(world, issuer)
    active = _read(world, token)
    assert active.status_code == 200 and active.json() == {"ok": True, "cancelled": False}
    _set_row(world, state=state, expiry=expiry)
    response = _read(world, token)
    assert response.status_code == 404 and response.json() == NOT_FOUND


@pytest.mark.parametrize("expiry", ["2032-02-01T00:00:00Z", "invalid-date", "2099-02-30T00:00:00Z"])
def test_expiry_is_parsed_and_not_treated_as_lexicographic_text(world, monkeypatch, expiry):
    from app import history_store_mesh

    monkeypatch.setattr(history_store_mesh, "_now_iso", lambda: "2032-02-01T00:00:00.500Z")
    _set_row(world, state="pending", expiry=expiry)
    response = _read(world, world.dispatch["cancel_token"])
    assert response.status_code == 404 and response.json() == NOT_FOUND


def test_unknown_dispatch_with_its_valid_hmac_is_still_rejected(world):
    source = world.client.app.state.oracle_mesh_return_source
    missing = "dsp-not-in-the-store"
    response = _read(world, source.cancel_check_token(missing), missing)
    assert response.status_code == 404 and response.json() == NOT_FOUND


def test_expired_dispatch_is_rejected_even_with_an_unexpired_claim(world):
    _run(world.store._run(
        "UPDATE oracle_mesh_dispatch SET expires_at=?, claimed_until=? WHERE dispatch_id=?",
        "2000-01-01T00:00:00Z", "2099-01-01T00:00:00Z", world.dispatch["dispatch_id"],
    ))
    response = _read(world, world.dispatch["cancel_token"])
    assert response.status_code == 404 and response.json() == NOT_FOUND


def test_cancel_poll_uses_one_consistent_lifecycle_and_stop_snapshot(world, monkeypatch):
    original = world.store.oracle_mesh_dispatch_cancellation
    calls = []

    async def finish_after_read(**kwargs):
        calls.append(kwargs)
        result = await original(**kwargs)
        if len(calls) == 1:
            await world.store._run("UPDATE oracle_mesh_dispatch SET state=? WHERE dispatch_id=?",
                                   "done", world.dispatch["dispatch_id"])
        return result

    monkeypatch.setattr(world.store, "oracle_mesh_dispatch_cancellation", finish_after_read)
    first = _read(world, world.dispatch["cancel_token"])
    assert first.status_code == 200 and first.json() == {"ok": True, "cancelled": False}
    assert len(calls) == 1
    second = _read(world, world.dispatch["cancel_token"])
    assert second.status_code == 404 and second.json() == NOT_FOUND


def test_unavailable_lifecycle_reader_preserves_safe_no_stop_response(world, monkeypatch):
    async def unavailable(**_kwargs):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(world.store, "oracle_mesh_dispatch_cancellation", unavailable)
    response = _read(world, world.dispatch["cancel_token"])
    assert response.status_code == 200
    assert response.json() == {"ok": True, "cancelled": False}
