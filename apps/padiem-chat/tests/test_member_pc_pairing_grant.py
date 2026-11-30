"""A confirmed active owner pairing authorizes its own PC, not another account's."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app import chat_pc_drive


_OWNER = "usr_" + "a" * 32
_OTHER = "usr_" + "b" * 32
_PC = "node/1/member-pc"


def _request(*, links, mapped=None):
    class Pairing:
        async def links_for_owner(self, *, user_id):
            return links.get(user_id, [])

    class Mesh:
        configured = True
        execution_mode = "mesh"

        def command_target(self, *, account_ref, device_id):
            return mapped

        def command_target_matches(self, *, account_ref, device_id):
            return [mapped] if mapped is not None else []

    state = SimpleNamespace(
        pc_device_pairing_store=Pairing(),
        oracle_mesh_return_source=Mesh(),
        control_plane_identity_authority=SimpleNamespace(
            resolve_connector_owner_scope=lambda: None,
        ),
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


@pytest.fixture
def scope(monkeypatch):
    async def resolve(*args, **kwargs):
        return {"account_ref": "tenant-1", "owner_subject_id": _OWNER}
    monkeypatch.setattr(chat_pc_drive, "mode_connector_read", resolve)


def _grant(request, *, owner=_OWNER, device=_PC):
    return asyncio.run(chat_pc_drive._check_mesh_grant(
        request, SimpleNamespace(session_id="session-1"),
        device_id=device, owner_ref=owner,
    ))


def test_new_member_active_pairing_grants_exact_device_without_legacy_map(scope):
    request = _request(links={_OWNER: [{
        "mesh_node_id": _PC, "state": "active", "user_id": _OWNER,
    }]})
    assert _grant(request) is True


def test_another_account_pc_is_never_granted(scope):
    request = _request(links={_OTHER: [{
        "mesh_node_id": _PC, "state": "active", "user_id": _OTHER,
    }]})
    assert _grant(request) is False


@pytest.mark.parametrize("rows", [
    [], [{"mesh_node_id": _PC, "state": "revoked"}],
    [{"mesh_node_id": "node/1/another-pc", "state": "active"}],
])
def test_unpaired_revoked_or_wrong_pc_denied(scope, rows):
    assert _grant(_request(links={_OWNER: rows})) is False


def test_legacy_map_still_authorizes_without_device_pin(scope):
    request = _request(links={}, mapped={"command_exec": True})
    assert _grant(request, device=None) is True


def test_execution_readiness_uses_same_grant_as_dispatch(scope):
    request = _request(links={_OWNER: [{
        "mesh_node_id": _PC, "state": "active", "user_id": _OWNER,
    }]})
    context = SimpleNamespace(
        selection_offline=False, selected_device_id=_PC,
        selected_confirmed=True, tool_available=True,
        execution_device_id=_PC,
    )
    result = asyncio.run(chat_pc_drive.pc_execution_readiness(
        request, SimpleNamespace(session_id="session-1"),
        owner_ref=_OWNER, device_id=_PC, context=context,
    ))
    assert result == (True, "ready")
    context.selection_offline = True
    result = asyncio.run(chat_pc_drive.pc_execution_readiness(
        request, SimpleNamespace(session_id="session-1"),
        owner_ref=_OWNER, device_id=_PC, context=context,
    ))
    assert result == (False, "device_offline")
