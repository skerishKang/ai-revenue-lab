"""Focused fail-closed checks for the owner command recovery boundary."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.pc_command_scope_recovery import active_owner_link


@pytest.mark.asyncio
async def test_owner_link_read_error_is_not_no_link():
    reader = AsyncMock(side_effect=RuntimeError("storage unavailable"))
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        pc_device_pairing_store=SimpleNamespace(list_helper_update_preferences=reader))))
    assert await active_owner_link(request, owner_id="owner", device_id="device.one") == "unavailable"


@pytest.mark.asyncio
async def test_owner_link_checks_exact_device_not_just_any_owned_link():
    reader = AsyncMock(return_value=[{"mesh_node_id": "device.other", "link_id": "link-a"}])
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        pc_device_pairing_store=SimpleNamespace(list_helper_update_preferences=reader))))
    assert await active_owner_link(request, owner_id="owner", device_id="device.one") == "absent"


@pytest.mark.asyncio
async def test_missing_target_without_any_owner_link_is_409():
    from app.pc_command_scope_recovery import missing_target_denial

    reader = AsyncMock(return_value=[])
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        pc_device_pairing_store=SimpleNamespace(list_helper_update_preferences=reader))))
    denial = await missing_target_denial(request, owner_id="owner", device_id="device.one", recovered=False)
    assert denial == (409, "pc_connection_required")


@pytest.mark.asyncio
async def test_no_owner_links_is_distinct_from_foreign_selection():
    reader = AsyncMock(return_value=[])
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        pc_device_pairing_store=SimpleNamespace(list_helper_update_preferences=reader))))
    assert await active_owner_link(request, owner_id="owner", device_id="device.one") == "empty"


@pytest.mark.asyncio
async def test_trusted_owner_with_established_scope_rechecks_link_before_queue(monkeypatch):
    from app import oracle_mesh_dispatch as dispatch, pc_helper_update_routes

    row = {"run_id": "run", "workspace_id": "tenant", "conversation_id": "conversation"}
    history = SimpleNamespace(
        get_claw_run=AsyncMock(return_value=row),
        get_local_task_correlation=AsyncMock(return_value=None),
        create_oracle_mesh_dispatch=AsyncMock(return_value={}),
    )
    reader = AsyncMock(return_value=[])
    source = SimpleNamespace(execution_mode=dispatch.EXECUTION_MODE_MESH)
    identity = SimpleNamespace(resolve_connector_owner_scope=AsyncMock(
        return_value={"account_ref": "account", "workspace_ref": "workspace"}))
    state = SimpleNamespace(history_store=history, control_plane_identity_authority=identity,
                            pc_device_pairing_store=SimpleNamespace(list_helper_update_preferences=reader))
    request = SimpleNamespace(app=SimpleNamespace(state=state), state=SimpleNamespace())
    monkeypatch.setattr(dispatch, "validate_established_scope", AsyncMock(return_value=None))
    monkeypatch.setattr(dispatch, "_channel_source", lambda request: source)
    monkeypatch.setattr(dispatch, "_command_intent_target", AsyncMock(
        return_value={"device_id": "device.one", "node_ref": "device.one"}))
    monkeypatch.setattr(pc_helper_update_routes, "command_update_denial", AsyncMock(return_value=None))
    session = SimpleNamespace(session_id="session", tenant_id="tenant")
    response = await dispatch.dispatch_oracle_mesh_command_intent(
        request, command="whoami", wire={"run_id": "run", "device_id": "device.one"},
        trusted_owner=(session, "owner", "tenant"),
    )
    assert reader.await_count == 1
    assert history.create_oracle_mesh_dispatch.await_count == 0
    assert response.status_code == 409


@pytest.mark.asyncio
async def test_ordinary_owner_with_ready_scope_checks_link_before_queue(monkeypatch):
    from app import oracle_mesh_dispatch as dispatch, pc_helper_update_routes

    row = {"run_id": "run", "workspace_id": "tenant", "conversation_id": "conversation"}
    history = SimpleNamespace(get_claw_run=AsyncMock(return_value=row),
        get_local_task_correlation=AsyncMock(return_value=None),
        create_oracle_mesh_dispatch=AsyncMock(return_value={}))
    reader = AsyncMock(return_value=[])
    state = SimpleNamespace(history_store=history, pc_device_pairing_store=SimpleNamespace(
        list_helper_update_preferences=reader), control_plane_identity_authority=SimpleNamespace(
        resolve_connector_owner_scope=AsyncMock(return_value={"account_ref": "account", "workspace_ref": "workspace"})))
    request = SimpleNamespace(app=SimpleNamespace(state=state), state=SimpleNamespace())
    session = SimpleNamespace(session_id="session", tenant_id="tenant")
    monkeypatch.setattr(dispatch, "_verified_owner_request", AsyncMock(return_value=(session, None)))
    monkeypatch.setattr(dispatch, "current_user_id", lambda request: "owner")
    monkeypatch.setattr(dispatch, "_dispatch_workspace_id", AsyncMock(return_value="tenant"))
    monkeypatch.setattr(dispatch, "validate_established_scope", AsyncMock(return_value=None))
    monkeypatch.setattr(dispatch, "_channel_source", lambda request: SimpleNamespace(execution_mode=dispatch.EXECUTION_MODE_MESH))
    monkeypatch.setattr(dispatch, "_command_intent_target", AsyncMock(
        return_value={"device_id": "device.one", "node_ref": "device.one"}))
    monkeypatch.setattr(pc_helper_update_routes, "command_update_denial", AsyncMock(return_value=None))
    response = await dispatch.dispatch_oracle_mesh_command_intent(
        request, command="whoami", wire={"run_id": "run", "device_id": "device.one"})
    assert response.status_code == 409
    assert reader.await_count == 1
    assert history.create_oracle_mesh_dispatch.await_count == 0


@pytest.mark.asyncio
async def test_unverified_node_alias_is_not_authorized_by_device_link():
    from app.pc_command_scope_recovery import final_link_denial

    reader = AsyncMock(return_value=[{"link_id": "link-a", "mesh_node_id": "device.one"}])
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        pc_device_pairing_store=SimpleNamespace(list_helper_update_preferences=reader))))
    denial = await final_link_denial(request, owner_id="owner", required=True,
                                     target={"device_id": "device.one", "node_ref": "foreign.node"})
    assert denial == (409, "pc_connection_required")


@pytest.mark.asyncio
async def test_unverified_device_alias_is_not_authorized_by_node_link():
    from app.pc_command_scope_recovery import final_link_denial

    reader = AsyncMock(return_value=[{"link_id": "link-a", "mesh_node_id": "mesh.node"}])
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        pc_device_pairing_store=SimpleNamespace(list_helper_update_preferences=reader))))
    denial = await final_link_denial(request, owner_id="owner", required=True,
                                     target={"device_id": "foreign.device", "node_ref": "mesh.node"})
    assert denial == (409, "pc_connection_required")


@pytest.mark.asyncio
async def test_owner_scoped_unambiguous_map_can_prove_adopted_device_alias():
    from app.oracle_mesh_source import OracleMeshReturnSource
    from app.pc_command_scope_recovery import final_link_denial

    reader = AsyncMock(return_value=[{"link_id": "link-a", "mesh_node_id": "device.one"}])
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        pc_device_pairing_store=SimpleNamespace(list_helper_update_preferences=reader))))
    row = {"account_ref": "account", "device_id": "device.one", "node_ref": "mesh.node",
           "root_ref": "root", "path_relative": "file.txt", "file_path": "C:/file.txt", "command_exec": True}
    source = OracleMeshReturnSource([row], "synthetic-secret-0123456789", "mesh")
    denial = await final_link_denial(request, owner_id="owner", required=True, source=source,
                                     account_ref="account", target={"device_id": "device.one", "node_ref": "mesh.node"})
    assert denial is None
    assert await final_link_denial(request, owner_id="other", required=True, source=source,
                                   account_ref="another-account", target={"device_id": "device.one", "node_ref": "mesh.node"}) == (409, "pc_connection_required")


@pytest.mark.asyncio
async def test_final_check_accepts_the_exact_owned_mesh_node():
    from app.pc_command_scope_recovery import final_link_denial

    reader = AsyncMock(return_value=[{"link_id": "link-a", "mesh_node_id": "mesh.node"}])
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        pc_device_pairing_store=SimpleNamespace(list_helper_update_preferences=reader))))
    denial = await final_link_denial(request, owner_id="owner", required=True,
                                     target={"device_id": "mesh.node", "node_ref": "mesh.node"})
    assert denial is None
    assert reader.await_count == 1


@pytest.mark.asyncio
async def test_malformed_owner_link_read_is_unavailable():
    reader = AsyncMock(return_value={"mesh_node_id": "device.one"})
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        pc_device_pairing_store=SimpleNamespace(list_helper_update_preferences=reader))))
    assert await active_owner_link(request, owner_id="owner", device_id="device.one") == "unavailable"


def _alias_review_row(account, device="device.one", node="mesh.node", path="file.txt", command=True):
    return {"account_ref": account, "device_id": device, "node_ref": node,
            "root_ref": "root", "path_relative": path, "file_path": "C:/file.txt",
            "command_exec": command}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rows,owner,account,linked,target,expected",
    [
        pytest.param([_alias_review_row("account"), _alias_review_row("account", path="other.txt")],
                     "owner", "account", "device.one", ("device.one", "mesh.node"), False,
                     id="duplicate-command-grants"),
        pytest.param([_alias_review_row("account"), _alias_review_row("account", node="mesh.other")],
                     "owner", "account", "device.one", ("device.one", "mesh.node"), False,
                     id="one-device-multiple-nodes"),
        pytest.param([_alias_review_row("account"), _alias_review_row("foreign", device="device.other")],
                     "owner", "account", "device.one", ("device.one", "mesh.node"), False,
                     id="same-node-different-account-device"),
        pytest.param([_alias_review_row("owner")],
                     "owner", "canonical.account", "device.one", ("device.one", "mesh.node"), True,
                     id="owner-key-fallback"),
        pytest.param([_alias_review_row("owner")],
                     "intruder", "canonical.account", "device.one", ("device.one", "mesh.node"), False,
                     id="foreign-owner-cannot-use-owner-key"),
        pytest.param([_alias_review_row("account", device="device.other", node="mesh.other")],
                     "owner", "account", "device.one", ("device.one", "mesh.node"), False,
                     id="mapping-absent"),
        pytest.param([_alias_review_row("account")],
                     "owner", "account", "mesh.node", ("mesh.node", "device.one"), False,
                     id="alias-reversed"),
        pytest.param([_alias_review_row("account", command=False)],
                     "owner", "account", "device.one", ("device.one", "mesh.node"), False,
                     id="no-command-grant"),
        pytest.param([_alias_review_row("account")],
                     "owner", "account", "mesh.node", ("device.one", "mesh.node"), True,
                     id="node-linked-forward-alias"),
    ],
)
async def test_real_map_alias_proof_is_unique_and_owner_scoped(rows, owner, account, linked, target, expected):
    from app.oracle_mesh_source import OracleMeshReturnSource
    from app.pc_command_scope_recovery import _verified_alias, final_link_denial

    source = OracleMeshReturnSource(rows, "synthetic-secret-0123456789", "mesh")
    device, node = target
    assert _verified_alias(source, owner_id=owner, account_ref=account,
                           device_id=device, node_id=node) is expected

    # This fake enforces the same owner-keyed list contract as the pairing store.
    async def owner_links(*, user_id):
        return ([{"link_id": "link-owner", "mesh_node_id": linked}]
                if user_id == owner else [])

    reader = AsyncMock(side_effect=owner_links)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        pc_device_pairing_store=SimpleNamespace(list_helper_update_preferences=reader))))
    denial = await final_link_denial(
        request, owner_id=owner, required=True, source=source, account_ref=account,
        target={"device_id": device, "node_ref": node},
    )
    assert denial == (None if expected else (409, "pc_connection_required"))
    assert reader.await_count >= 1
    assert all(call.kwargs == {"user_id": owner} for call in reader.await_args_list)


@pytest.mark.asyncio
async def test_alias_mapping_for_other_owner_never_borrows_their_pairing():
    from app.oracle_mesh_source import OracleMeshReturnSource
    from app.pc_command_scope_recovery import final_link_denial

    source = OracleMeshReturnSource([_alias_review_row("foreign")],
                                    "synthetic-secret-0123456789", "mesh")

    async def owner_links(*, user_id):
        return ([{"link_id": "foreign-link", "mesh_node_id": "device.one"}]
                if user_id == "foreign" else [])

    reader = AsyncMock(side_effect=owner_links)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        pc_device_pairing_store=SimpleNamespace(list_helper_update_preferences=reader))))
    assert await final_link_denial(
        request, owner_id="owner", required=True, source=source, account_ref="account",
        target={"device_id": "device.one", "node_ref": "mesh.node"},
    ) == (409, "pc_connection_required")
    assert reader.await_count == 2
    assert all(call.kwargs == {"user_id": "owner"} for call in reader.await_args_list)
