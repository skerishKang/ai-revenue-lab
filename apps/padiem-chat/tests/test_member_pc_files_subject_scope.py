"""An exact active owner pairing resolves PC file context without legacy subject."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app import oracle_mesh_engine_auth as engine_auth
from app import oracle_mesh_dispatch as dispatch
from app.mcp_gateway_execution import (
    _pc_relative_inside_roots, _registered_pc_folders,
)

_OWNER = "usr_" + "a" * 32
_OTHER = "usr_" + "b" * 32
_DEVICE = "node/1/member-pc"
_ROOT = {"label": "Drive", "path": "D:/"}


def _request(*, rows, mapped=None):
    class Pairing:
        async def links_for_owner(self, *, user_id):
            return rows.get(user_id, [])

    class Mesh:
        configured = True
        execution_mode = "mesh"

        def command_target(self, *, account_ref, device_id):
            return mapped

    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        pc_device_pairing_store=Pairing(),
        oracle_mesh_return_source=Mesh(),
        control_plane_identity_authority=SimpleNamespace(
            resolve_connector_owner_scope=lambda: None,
        ),
        oracle_mesh_legacy_map_lane=True,
    )))


def _session():
    return SimpleNamespace(session_id="verified-session", tenant_id="workspace")


def _active(owner=_OWNER):
    return {"user_id": owner, "mesh_node_id": _DEVICE,
            "state": "active", "roots": [_ROOT]}


@pytest.fixture
def missing_subject(monkeypatch):
    async def unavailable(*_args, **_kwargs):
        raise RuntimeError("subject_unavailable")
    monkeypatch.setattr(engine_auth, "mode_connector_read", unavailable)
    monkeypatch.setattr(dispatch, "mode_connector_read", unavailable)


def _resolve(request, *, owner=_OWNER, device=_DEVICE):
    return asyncio.run(engine_auth._engine_pc_files_target(
        request, session=_session(), selected_device_id=device, user_id=owner,
    ))


def test_member_absolute_path_and_registered_folders(missing_subject):
    request = _request(rows={_OWNER: [_active()]})
    resolved, error = _resolve(request)
    assert error is None
    assert resolved["authorized"] is True
    assert resolved["account_ref"] == _OWNER
    assert resolved["target"]["device_id"] == _DEVICE
    folders = asyncio.run(_registered_pc_folders(
        request, session=_session(), user_id=_OWNER, device_id=_DEVICE,
    ))
    assert folders == [{"name": "Drive", "path": "D:/"}]
    assert _pc_relative_inside_roots(r"D:\example", folders) == (
        "Drive/example", "inside",
    )
    assert _pc_relative_inside_roots("D:\\", folders) == (None, "root")
    assert _pc_relative_inside_roots(r"C:\other", folders)[1] == "outside"


def test_registered_folders_without_explicit_device_pin(missing_subject):
    request = _request(rows={_OWNER: [_active()]})
    resolved, error = _resolve(request, device=None)
    assert error is None
    assert resolved["target"]["device_id"] == _DEVICE


@pytest.mark.parametrize("bad_rows", [
    {_OTHER: [_active(_OTHER)]},
    {_OWNER: [{**_active(), "state": "revoked"}]},
    {_OWNER: [{**_active(), "user_id": _OTHER}]},
])
def test_unowned_or_revoked_member_pc_denied(missing_subject, bad_rows):
    resolved, error = _resolve(_request(rows=bad_rows))
    assert resolved is None
    assert error is not None
    assert error.status_code == 503


def test_shared_exact_pairing_authority(missing_subject):
    assert dispatch._paired_scope_without_subject is engine_auth._paired_scope_without_subject
    request = _request(rows={_OWNER: [_active()]})
    accepted = asyncio.run(dispatch._paired_scope_without_subject(
        request, owner_id=_OWNER, workspace_id="workspace",
        device_id=_DEVICE, allowed=True,
    ))
    assert accepted == {"account_ref": _OWNER, "workspace_ref": "workspace"}
    request = _request(rows={_OWNER: [{**_active(), "state": "revoked"}]})
    rejected = asyncio.run(dispatch._paired_scope_without_subject(
        request, owner_id=_OWNER, workspace_id="workspace",
        device_id=_DEVICE, allowed=True,
    ))
    assert rejected is None


def test_existing_canonical_scope_map_fallback(monkeypatch):
    async def canonical(*_args, **_kwargs):
        return {"account_ref": "canonical", "workspace_ref": "workspace"}
    monkeypatch.setattr(engine_auth, "mode_connector_read", canonical)
    request = _request(
        rows={},
        mapped={"node_ref": _DEVICE, "device_id": _DEVICE,
                "file_path": "C:/Users/operator/sample.txt"},
    )
    resolved, error = _resolve(request)
    assert error is None
    assert resolved["account_ref"] == "canonical"
    assert resolved["workspace_ref"] == "workspace"
    assert resolved["roots"]


def test_missing_scope_without_pairing_still_denied(missing_subject):
    resolved, error = _resolve(_request(rows={}))
    assert resolved is None
    assert error is not None
    assert error.status_code == 503

@pytest.mark.parametrize("incomplete", [
    {}, {"account_ref": "canonical"}, {"workspace_ref": "workspace"},
    {"account_ref": "", "workspace_ref": "workspace"},
])
def test_missing_scope_fields_use_exact_active_pairing(monkeypatch, incomplete):
    async def incomplete_scope(*_args, **_kwargs):
        return incomplete
    monkeypatch.setattr(engine_auth, "mode_connector_read", incomplete_scope)
    request = _request(rows={_OWNER: [_active()]})
    resolved, error = _resolve(request)
    assert error is None
    assert resolved["account_ref"] == _OWNER
    assert resolved["workspace_ref"] == "workspace"


def test_revoked_pairing_cannot_list_registered_folders(missing_subject):
    request = _request(rows={_OWNER: [{**_active(), "state": "revoked"}]})
    folders = asyncio.run(_registered_pc_folders(
        request, session=_session(), user_id=_OWNER, device_id=_DEVICE,
    ))
    assert folders == []
