"""MCP #9213: a new member's active pairing grants only that owner's PC.

All identities and devices in this module are synthetic. No live PC is called.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app import chat_pc_drive as drive
from app import mcp_device_selection as selection
from app.mcp_pc_execution_ready import pc_execution_denial

OWNER = "usr_" + "a" * 32
FOREIGN = "usr_" + "b" * 32
DEVICE = "node/mesh-test-a/node-111aaa"
OTHER_PC = "node/mesh-test-b/node-222bbb"


def run(value):
    return asyncio.run(value)


class Pairings:
    def __init__(self):
        self.links = {OWNER: [{"mesh_node_id": DEVICE, "state": "active"}]}

    async def links_for_owner(self, *, user_id):
        return list(self.links.get(user_id, ()))


class MaplessMesh:
    configured = True
    execution_mode = "mesh"

    def command_target(self, *, account_ref, device_id=None):
        return None

    def command_target_matches(self, *, account_ref, device_id=None):
        return []


def request(pairings=None):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        oracle_mesh_return_source=MaplessMesh(),
        pc_device_pairing_store=pairings or Pairings(),
        control_plane_identity_authority=SimpleNamespace(
            resolve_connector_owner_scope=lambda **kwargs: None,
        ),
    )))


@pytest.fixture
def grant_env(monkeypatch):
    async def owner_scope(*args, **kwargs):
        return {"account_ref": "scope-" + OWNER, "owner_subject_id": OWNER}
    monkeypatch.setattr(drive, "mode_connector_read", owner_scope)
    return request()


def test_newly_paired_member_passes_execution_grant_with_no_map_row(grant_env):
    denied = []
    assert run(drive._check_mesh_grant(
        grant_env, SimpleNamespace(session_id="session"),
        device_id=DEVICE, owner_ref=OWNER, denied_reason=denied,
    )) is True
    assert denied == []


def test_another_accounts_pc_is_never_granted(grant_env):
    denied = []
    assert run(drive._check_mesh_grant(
        grant_env, SimpleNamespace(session_id="session"),
        device_id=OTHER_PC, owner_ref=OWNER, denied_reason=denied,
    )) is False
    assert denied == ["mesh_command_target_not_found"]


def test_revoke_and_pause_remove_execution_authority(grant_env):
    store = grant_env.app.state.pc_device_pairing_store
    store.links[OWNER] = []
    assert run(drive._check_mesh_grant(
        grant_env, SimpleNamespace(session_id="session"),
        device_id=DEVICE, owner_ref=OWNER,
    )) is False


def test_foreign_account_cannot_use_another_members_pair(grant_env):
    assert run(drive._check_mesh_grant(
        grant_env, SimpleNamespace(session_id="session"),
        device_id=DEVICE, owner_ref=FOREIGN,
    )) is False


def test_legacy_map_grant_for_active_owner_still_passes(grant_env):
    class Legacy(MaplessMesh):
        def command_target(self, *, account_ref, device_id=None):
            return {"account_ref": account_ref, "device_id": device_id,
                    "node_ref": device_id, "command_exec": True}
    grant_env.app.state.oracle_mesh_return_source = Legacy()
    assert run(drive._check_mesh_grant(
        grant_env, SimpleNamespace(session_id="session"),
        device_id=DEVICE, owner_ref=OWNER,
    )) is True


@pytest.mark.parametrize("ctx, expected", [
    ({"selected_confirmed": False, "tool_available": True,
      "execution_device_id": DEVICE}, "selected_device_unconfirmed"),
    ({"selected_confirmed": True, "tool_available": False,
      "execution_device_id": DEVICE}, "pc_tool_unavailable"),
    ({"selected_confirmed": True, "tool_available": True,
      "execution_device_id": OTHER_PC}, "execution_device_mismatch"),
])
def test_execution_and_devices_explain_identical_preflight_gates(ctx, expected):
    async def must_not_grant(*args, **kwargs):
        pytest.fail("preflight must reject before Mesh authorization")
    reason = run(pc_execution_denial(
        request(), session=SimpleNamespace(session_id="s"),
        owner_id=OWNER, device_id=DEVICE, context=SimpleNamespace(**ctx),
        check_mesh_grant=must_not_grant,
    ))
    assert reason == expected


def test_device_directory_is_ready_only_when_execution_admits(monkeypatch):
    async def devices(*args, **kwargs):
        return [
            {"device_id": DEVICE, "name": None, "id6": "111aaa", "online": True},
            {"device_id": OTHER_PC, "name": None, "id6": "222bbb", "online": False},
        ]
    async def owner(*args, **kwargs):
        return SimpleNamespace(session_id="s"), OWNER, "workspace"
    async def context(*args, **kwargs):
        return SimpleNamespace(selected_confirmed=True, tool_available=True,
                               execution_device_id=DEVICE)
    async def grant(request, session, *, device_id, owner_ref, denied_reason=None):
        return device_id == DEVICE and owner_ref == OWNER
    monkeypatch.setattr(selection, "owner_devices", devices)
    monkeypatch.setattr(drive, "_resolve_chat_owner", owner)
    monkeypatch.setattr(drive, "_check_mesh_grant", grant)
    from app import pc_work_context
    monkeypatch.setattr(pc_work_context, "resolve_pc_work_context", context)
    principal = {"device_scope": "all", "device_id": DEVICE}
    rows = run(selection.list_owner_devices(
        request(), owner_id=OWNER, principal=principal,
    ))
    assert [(r["ready"], r["reason"]) for r in rows] == [
        (True, None), (False, "device_offline"),
    ]
    assert rows[0]["default"] and rows[0]["in_scope"]
    assert rows[1]["in_scope"]


def test_device_not_in_token_scope_is_never_ready(monkeypatch):
    async def devices(*args, **kwargs):
        return [{"device_id": DEVICE, "name": None,
                 "id6": "111aaa", "online": True}]
    monkeypatch.setattr(selection, "owner_devices", devices)
    rows = run(selection.list_owner_devices(
        request(), owner_id=OWNER,
        principal={"device_scope": "selected", "device_scope_json": "[]",
                   "device_id": DEVICE},
    ))
    assert rows[0]["in_scope"] is False
    assert rows[0]["ready"] is False
    assert rows[0]["reason"] == "device_not_in_token_scope"


def test_active_pairing_preflight_is_shared_with_pc_list(monkeypatch, grant_env):
    async def allow(*args, **kwargs):
        return await drive._check_mesh_grant(*args, **kwargs)
    async def context(*args, **kwargs):
        return SimpleNamespace(selected_confirmed=True, tool_available=True,
                               execution_device_id=DEVICE)
    from app import pc_work_context
    monkeypatch.setattr(pc_work_context, "resolve_pc_work_context", context)
    async def devices(*args, **kwargs):
        return [{"device_id": DEVICE, "name": None, "id6": "111aaa", "online": True}]
    async def owner(*args, **kwargs):
        return SimpleNamespace(session_id="s"), OWNER, "workspace"
    monkeypatch.setattr(selection, "owner_devices", devices)
    monkeypatch.setattr(drive, "_resolve_chat_owner", owner)
    rows = run(selection.list_owner_devices(
        grant_env, owner_id=OWNER,
        principal={"device_scope": "all", "device_id": DEVICE},
    ))
    assert rows[0]["ready"] is True
    # The actual pc_list preflight calls this identical shared checker.
    assert run(pc_execution_denial(
        grant_env, session=SimpleNamespace(session_id="s"),
        owner_id=OWNER, device_id=DEVICE, context=run(context()),
        check_mesh_grant=allow,
    )) is None
