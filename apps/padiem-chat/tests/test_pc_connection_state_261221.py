"""1단계-①: one PC connection state, one online rule, one readiness truth.

Covers the contract:
* the screen (`/api/pc/pairings`, `_presence_view`) and the execution probe
  give the same verdict for the same presence row (Broker source, a filled
  credential generation, and a 181-second-old receipt each read offline);
* a normal owner PC link (single active record, no legacy map) is `ready`
  only when it is online, the helper reported ready, and no required update
  is pending - the same owner-link condition #10234 uses for the grant;
* paused links report `paused`, a missing helper reports `preparing`, and a
  failed read reports `check_failed`;
* Chat's connection guidance and the PC-tool omission reason read the same
  state function.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app import chat_pc_drive, chat_pc_exclusion
from app.chat_pc_drive import (
    PC_CONNECTION_AVAILABLE,
    PC_CONNECTION_UNKNOWN,
    chat_pc_connection_state,
)
from app.claw_local_access_source import (
    mesh_presence_connected,
    mesh_presence_online,
    presence_online,
)
from app.pc_connection_state import (
    STATE_CHECK_FAILED,
    STATE_NONE,
    STATE_OFFLINE,
    STATE_PAUSED,
    STATE_PREPARING,
    STATE_READY,
    resolve_pc_connection_state,
)
from app.pc_device_pairing_routes import _presence_view
from app.pc_work_context import _mesh_presence_probe
from _support.pc_connection_state import (
    MISSING_STATE,
    NODE,
    OWNER,
    OTHER,
    DriveStore,
    PairingStore,
    PresenceStore,
    SelectionStore,
    _helper_row,
    _link,
    _owner,
    _presence_row,
    _request,
    _true,
)

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("label,source,generation,age", [
    ("broker_source", "broker", 3, 5),
    ("credential_generation_filled", "mesh", 7, 5),
    ("stale_181_seconds", "mesh", None, 181),
])
async def test_screen_and_execution_share_the_one_presence_verdict(
    label, source, generation, age,
):
    now = datetime.now(timezone.utc)
    row = _presence_row(now, age=age, source=source, generation=generation)
    request = _request(
        pairing=PairingStore([_link()]),
        presence=PresenceStore(row),
        drive=DriveStore(_helper_row(now)),
    )
    expected = presence_online(row, device_id=NODE, now=now)
    assert expected is False, label
    assert mesh_presence_online(row, device_id=NODE, now=now) is expected
    assert mesh_presence_connected(row, device_id=NODE, now=now) is expected
    probe_online, _receipt, load = await _mesh_presence_probe(
        request, device_id=NODE, now=now,
    )
    assert (probe_online, load) == (expected, "ok")
    view = await _presence_view(PresenceStore(row), device_id=NODE, now=now)
    assert view["online"] is expected
    state = await resolve_pc_connection_state(
        request, owner_id=OWNER, link=_link(), now=now,
    )
    assert state.state == STATE_OFFLINE
    assert state.online is expected


async def test_a_fresh_mesh_only_receipt_is_online_for_screen_probe_and_state():
    now = datetime.now(timezone.utc)
    row = _presence_row(now)
    request = _request(
        pairing=PairingStore([_link()]),
        presence=PresenceStore(row),
        drive=DriveStore(_helper_row(now)),
    )
    for verdict in (
        presence_online(row, device_id=NODE, now=now),
        mesh_presence_online(row, device_id=NODE, now=now),
        mesh_presence_connected(row, device_id=NODE, now=now),
        (await _mesh_presence_probe(request, device_id=NODE, now=now))[0],
        (await _presence_view(PresenceStore(row), device_id=NODE, now=now))["online"],
    ):
        assert verdict is True


async def test_ready_matches_the_10234_grant_and_is_available_in_chat(monkeypatch):
    now = datetime.now(timezone.utc)
    request = _request(
        pairing=PairingStore([_link()]),
        presence=PresenceStore(_presence_row(now)),
        drive=DriveStore(_helper_row(now)),
    )
    state = await resolve_pc_connection_state(
        request, owner_id=OWNER, device_id=NODE, now=now,
    )
    assert state.state == STATE_READY
    assert state.online is True
    assert state.command_ready == "ready"
    assert state.command_ready_reason is None
    granted = await chat_pc_drive._check_mesh_grant(
        request, SimpleNamespace(session_id="session-1"),
        device_id=NODE, owner_ref=OWNER,
    )
    assert granted is True
    monkeypatch.setattr(chat_pc_drive, "_resolve_chat_owner", _owner)
    assert await chat_pc_connection_state(request, uid=OWNER) == PC_CONNECTION_AVAILABLE


async def test_pairing_list_adds_connection_state_from_the_same_verdict():
    from _support.pc_device_pairing import app_with, client, store

    pairing = store()
    now = datetime.now(timezone.utc)
    issued = await pairing.issue_code(user_id=OWNER, issued_at=now)
    await pairing.redeem_code(
        code=issued["code"], mesh_node_id=NODE, label="작업 PC",
        now=now, verified=True,
    )
    app = app_with(pairing)
    app.state.mesh_device_presence_store = PresenceStore(_presence_row(now))
    app.state.mesh_device_drive_store = DriveStore(_helper_row(now))
    app.state.oracle_mesh_return_source = SimpleNamespace(
        configured=True, execution_mode="mesh",
    )
    async with client(app, user_id=OWNER) as session:
        response = await session.get("/api/pc/pairings")
    status, body = response.status_code, response.json()
    assert status == 200
    row = body["links"][0]
    assert row["connection_state"] == STATE_READY
    assert row["online"] is True
    assert row["command_ready"] == "ready"
    assert row["command_ready_reason"] is None


async def test_ready_requires_the_same_mesh_execution_gate_as_the_grant():
    now = datetime.now(timezone.utc)
    request = _request(
        pairing=PairingStore([_link()]),
        presence=PresenceStore(_presence_row(now)),
        drive=DriveStore(_helper_row(now)),
        mesh=False,
    )
    state = await resolve_pc_connection_state(
        request, owner_id=OWNER, device_id=NODE, now=now,
    )
    assert state.state == STATE_CHECK_FAILED
    assert state.online is True
    granted = await chat_pc_drive._check_mesh_grant(
        request, SimpleNamespace(session_id="session-1"),
        device_id=NODE, owner_ref=OWNER,
    )
    assert granted is False


async def test_foreign_or_unowned_link_is_none_even_when_online():
    now = datetime.now(timezone.utc)
    request = _request(
        pairing=PairingStore([_link(user_id=OTHER)]),
        presence=PresenceStore(_presence_row(now)),
        drive=DriveStore(_helper_row(now)),
    )
    foreign = await resolve_pc_connection_state(
        request, owner_id=OWNER, link=_link(user_id=OTHER), now=now,
    )
    assert foreign.state == STATE_NONE
    assert foreign.online is False
    missing_owner = {
        key: value for key, value in _link().items() if key != "user_id"
    }
    unowned = await resolve_pc_connection_state(
        request, owner_id=OWNER, link=missing_owner, now=now,
    )
    assert unowned.state == STATE_NONE


async def test_required_helper_update_turns_ready_into_preparing(monkeypatch):
    now = datetime.now(timezone.utc)
    from app import pc_helper_update_policy as policy
    from app import pc_helper_version_routes as version_routes

    monkeypatch.setattr(
        version_routes, "helper_manifest",
        lambda state: {
            "version": "0.4.0", "sha256": "a" * 64,
            "min_supported_version": "0.3.0",
        },
    )

    async def update_required(state, *, device_id, now):
        return {"update_required": True, "update_available": True}

    monkeypatch.setattr(policy, "load_update_view", update_required)
    request = _request(
        pairing=PairingStore([_link()]),
        presence=PresenceStore(_presence_row(now)),
        drive=DriveStore(_helper_row(now)),
    )
    state = await resolve_pc_connection_state(
        request, owner_id=OWNER, device_id=NODE, now=now,
    )
    assert state.state == STATE_PREPARING
    assert state.online is True
    assert state.command_ready == "ready"


async def test_paused_link_is_paused_and_cannot_be_ready(monkeypatch):
    now = datetime.now(timezone.utc)
    paused = _link(
        paused=True, paused_at=(now - timedelta(minutes=5)).isoformat(),
    )
    request = _request(
        pairing=PairingStore([paused]),
        presence=PresenceStore(_presence_row(now)),
        drive=DriveStore(_helper_row(now)),
        selection=SelectionStore(NODE),
    )
    listed = await resolve_pc_connection_state(
        request, owner_id=OWNER, link=paused, now=now,
    )
    assert listed.state == STATE_PAUSED
    owner_state = await resolve_pc_connection_state(
        request, owner_id=OWNER, device_id=NODE, now=now,
    )
    assert owner_state.state == STATE_PAUSED
    assert owner_state.online is False
    monkeypatch.setattr(chat_pc_drive, "_resolve_chat_owner", _owner)
    assert await chat_pc_connection_state(
        request, uid=OWNER, requested_device_id=NODE,
    ) == PC_CONNECTION_UNKNOWN
    monkeypatch.setattr(
        chat_pc_drive, "chat_pc_route_declares_tools",
        lambda request, model_id: _true(),
    )
    reason = await chat_pc_exclusion.pc_tool_omission_reason(
        request, uid=OWNER, model_id="supported/model",
    )
    assert reason == "selected_device_unconfirmed"


async def _true():
    return True


@pytest.mark.parametrize("helper_row_kind", ["missing_task", "no_report"])
async def test_online_pc_without_a_ready_helper_is_preparing(
    helper_row_kind, monkeypatch,
):
    now = datetime.now(timezone.utc)
    helper_row = (
        _helper_row(now, MISSING_STATE) if helper_row_kind == "missing_task" else None
    )
    request = _request(
        pairing=PairingStore([_link()]),
        presence=PresenceStore(_presence_row(now)),
        drive=DriveStore(helper_row),
    )
    state = await resolve_pc_connection_state(
        request, owner_id=OWNER, device_id=NODE, now=now,
    )
    assert state.state == STATE_PREPARING
    assert state.online is True
    assert state.command_ready != "ready"
    if helper_row_kind == "missing_task":
        assert state.command_ready == "not_ready"
        assert state.command_ready_reason == "helper_missing"
        assert state.helper_state == "missing"
    else:
        assert state.command_ready == "unknown"
        assert state.helper_state is None
    monkeypatch.setattr(chat_pc_drive, "_resolve_chat_owner", _owner)
    assert await chat_pc_connection_state(request, uid=OWNER) == PC_CONNECTION_UNKNOWN


async def test_failed_lookups_are_check_failed():
    now = datetime.now(timezone.utc)
    presence_broken = _request(
        pairing=PairingStore([_link()]),
        presence=PresenceStore(error=RuntimeError("presence store down")),
        drive=DriveStore(_helper_row(now)),
    )
    presence_state = await resolve_pc_connection_state(
        presence_broken, owner_id=OWNER, link=_link(), now=now,
    )
    assert presence_state.state == STATE_CHECK_FAILED
    assert presence_state.online is False

    helper_broken = _request(
        pairing=PairingStore([_link()]),
        presence=PresenceStore(_presence_row(now)),
        drive=DriveStore(helper_error=RuntimeError("helper store down")),
    )
    helper_state = await resolve_pc_connection_state(
        helper_broken, owner_id=OWNER, link=_link(), now=now,
    )
    assert helper_state.state == STATE_CHECK_FAILED
    assert helper_state.online is True
    assert helper_state.command_ready == "unknown"

    link_broken = _request(
        pairing=PairingStore(links_error=RuntimeError("pairing store down")),
        presence=PresenceStore(_presence_row(now)),
        drive=DriveStore(_helper_row(now)),
    )
    link_state = await resolve_pc_connection_state(link_broken, owner_id=OWNER)
    assert link_state.state == STATE_CHECK_FAILED
