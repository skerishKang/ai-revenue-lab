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


def test_member_pairing_precedes_missing_owner_scope(monkeypatch):
    async def missing_subject(*_args, **_kwargs):
        raise RuntimeError("subject_unavailable")

    monkeypatch.setattr(chat_pc_drive, "mode_connector_read", missing_subject)
    active = {"mesh_node_id": _PC, "state": "active", "user_id": _OWNER}
    assert _grant(_request(links={_OWNER: [active]})) is True

    # Another account's PC and a revoked row cannot borrow that shortcut.
    other = {"mesh_node_id": _PC, "state": "active", "user_id": _OTHER}
    assert _grant(_request(links={_OTHER: [other]})) is False
    assert _grant(_request(links={_OWNER: [{**active, "state": "revoked"}]})) is False
    assert _grant(_request(links={_OWNER: [{**active, "user_id": _OTHER}]})) is False


@pytest.mark.parametrize("stage,expected", [
    ("session", "canonical_session_absent"),
    ("source", "mesh_source_unconfigured"),
    ("mode", "mesh_mode_unavailable"),
    ("identity", "identity_authority_unavailable"),
    ("scope", "owner_scope_resolution_failed"),
    ("account", "owner_scope_account_unavailable"),
])
def test_early_mesh_denials_have_exact_reason(monkeypatch, stage, expected):
    async def scope(*args, **kwargs):
        if stage == "scope":
            raise RuntimeError("subject_unavailable")
        return {} if stage == "account" else {"account_ref": "tenant-1"}

    monkeypatch.setattr(chat_pc_drive, "mode_connector_read", scope)
    request = _request(links={})
    state = request.app.state
    session = SimpleNamespace(session_id="session-1")
    if stage == "session":
        session = None
    elif stage == "source":
        state.oracle_mesh_return_source.configured = False
    elif stage == "mode":
        state.oracle_mesh_return_source.execution_mode = "disabled"
    elif stage == "identity":
        state.control_plane_identity_authority = None
    denied = []
    assert asyncio.run(chat_pc_drive._check_mesh_grant(
        request, session, device_id=_PC, owner_ref=_OWNER,
        denied_reason=denied,
    )) is False
    assert denied == [expected]


def test_pinned_offline_precedes_paired_grant():
    from datetime import datetime, timezone

    request = _request(links={_OWNER: [{
        "mesh_node_id": _PC, "state": "active", "user_id": _OWNER,
    }]})
    request.app.state.mesh_device_presence_store = SimpleNamespace(
        load=lambda *, device_id: {
            "device_id": device_id,
            "source": "mesh",
            "connected": False,
            "received_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    context = SimpleNamespace(
        selection_offline=False, selected_confirmed=True, tool_available=True,
        execution_device_id=_PC,
    )
    async def unexpected_grant(*args, **kwargs):
        raise AssertionError("offline PC must not reach grant")

    result = asyncio.run(chat_pc_drive.pc_execution_readiness(
        request, SimpleNamespace(session_id="session-1"),
        owner_ref=_OWNER, device_id=_PC, context=context,
        grant_check=unexpected_grant,
    ))
    assert result == (False, "device_offline")


# The one online rule accepts only a fresh connected Mesh-only receipt with no
# Broker credential generation; a Broker-labeled receipt reads as offline.
@pytest.mark.parametrize("source,age_seconds,connected,expected", [
    ("mesh", 5, True, (True, "ready")),
    ("broker", 5, True, (False, "device_offline")),
    ("broker", 185, True, (False, "device_offline")),
    ("mesh", 185, True, (False, "device_offline")),
    ("broker", 5, False, (False, "device_offline")),
])
def test_member_receipt_connectivity_before_grant(
    scope, source, age_seconds, connected, expected,
):
    from datetime import datetime, timedelta, timezone

    request = _request(links={_OWNER: [{
        "mesh_node_id": _PC, "state": "active", "user_id": _OWNER,
    }]})
    request.app.state.mesh_device_presence_store = SimpleNamespace(
        load=lambda *, device_id: {
            "device_id": device_id,
            "source": source,
            "connected": connected,
            "received_at": (
                datetime.now(timezone.utc) - timedelta(seconds=age_seconds)
            ).isoformat(),
        },
    )
    context = SimpleNamespace(
        selection_offline=False, selected_confirmed=True, tool_available=True,
        execution_device_id=_PC,
    )
    result = asyncio.run(chat_pc_drive.pc_execution_readiness(
        request, SimpleNamespace(session_id="session-1"),
        owner_ref=_OWNER, device_id=_PC, context=context,
    ))
    assert result == expected


def test_missing_receipt_checks_grant_without_inventing_offline(scope):
    request = _request(links={_OWNER: [{
        "mesh_node_id": _PC, "state": "active", "user_id": _OWNER,
    }]})
    request.app.state.mesh_device_presence_store = SimpleNamespace(
        load=lambda *, device_id: None,
    )
    context = SimpleNamespace(
        selection_offline=False, selected_confirmed=True, tool_available=True,
        execution_device_id=_PC,
    )
    result = asyncio.run(chat_pc_drive.pc_execution_readiness(
        request, SimpleNamespace(session_id="session-1"),
        owner_ref=_OWNER, device_id=_PC, context=context,
    ))
    assert result == (True, "ready")
