"""Fixed updater controls use the owner route and actual command dispatcher."""
import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from test_8204_pc_helper_update_routes import setup, DEVICE
from app import pc_helper_update_routes as routes, pc_file_exchange_routes as files
from app import oracle_mesh_dispatch as dispatch, oracle_mesh_read_return_routes as mesh


@pytest.mark.parametrize('payload', [{'action': 'update'}, {'action': 'auto', 'enabled': False}, {'action': 'auto', 'enabled': True}])
def test_owner_fixed_control_without_b62(setup, monkeypatch, payload):
    req, store, sent = setup
    req.payload = payload
    history = NS(get_claw_run=AsyncMock(return_value={'run_id': 'run', 'workspace_id': 'workspace', 'conversation_id': 'conversation'}),
                 get_local_task_correlation=AsyncMock(return_value=None),
                 create_oracle_mesh_dispatch=AsyncMock(return_value={'dispatch_id': 'd', 'state': 'queued', 'expires_at': 'later'}))
    req.app.state.history_store = history
    req.app.state.control_plane_identity_authority = NS(resolve_connector_owner_scope=AsyncMock(return_value={'account_ref': 'account', 'workspace_ref': 'workspace'}))
    monkeypatch.setattr(files, '_owner', AsyncMock(return_value=(NS(session_id='s', tenant_id='tenant'), 'alice', 'workspace')))
    monkeypatch.setattr(files, '_staged', AsyncMock(side_effect=lambda result, **kw: result))
    monkeypatch.setattr(mesh, 'dispatch_oracle_mesh_command_intent', dispatch.dispatch_oracle_mesh_command_intent)
    monkeypatch.setattr(dispatch, '_channel_source', lambda r: NS(execution_mode=dispatch.EXECUTION_MODE_MESH))
    monkeypatch.setattr(dispatch, 'validate_established_scope', AsyncMock(return_value='unavailable'))
    response = asyncio.run(routes.change_update(req))
    assert response.status_code == 200, response.body
    assert history.create_oracle_mesh_dispatch.await_count == 1
    assert history.create_oracle_mesh_dispatch.await_args.kwargs['user_mode'] is True


@pytest.mark.parametrize('case', ['foreign', 'shared', 'invalid', 'revoked'])
def test_route_denies_invalid_or_revoked_owner(setup, monkeypatch, case):
    req, store, sent = setup
    req.payload = {'action': 'update'}
    if case == 'foreign':
        req.user = 'bob'
    elif case == 'shared':
        store.owners = ['alice', 'bob']
    elif case == 'invalid':
        req.payload['command'] = 'whoami'
    else:
        original = store.list_helper_update_preferences
        count = 0
        async def revoked(*, user_id):
            nonlocal count
            count += 1
            return await original(user_id=user_id) if count == 1 else []
        store.list_helper_update_preferences = revoked
        monkeypatch.setattr(mesh, 'dispatch_oracle_mesh_command_intent', dispatch.dispatch_oracle_mesh_command_intent)
        req.app.state.history_store = NS(get_claw_run=AsyncMock(return_value={'run_id':'run','workspace_id':'workspace','conversation_id':'c'}), get_local_task_correlation=AsyncMock(), create_oracle_mesh_dispatch=AsyncMock())
        req.app.state.control_plane_identity_authority = NS(resolve_connector_owner_scope=AsyncMock(return_value={'account_ref':'account','workspace_ref':'workspace'}))
        monkeypatch.setattr(files, '_owner', AsyncMock(return_value=(NS(session_id='s',tenant_id='tenant'), 'alice','workspace')))
        monkeypatch.setattr(files, '_staged', AsyncMock(side_effect=lambda result, **kw: result))
        monkeypatch.setattr(dispatch, '_channel_source', lambda r: NS(execution_mode=dispatch.EXECUTION_MODE_MESH))
    response = asyncio.run(routes.change_update(req))
    assert response.status_code in (400, 403, 404, 409), response.body
    assert not sent
    if case == 'revoked':
        assert req.app.state.history_store.create_oracle_mesh_dispatch.await_count == 0


@pytest.mark.parametrize('change', [
    {'command': 'whoami'},
    {'command': routes.control_command(auto=True) + ';whoami'},
    {'wire': {'run_id': 'run', 'device_id': DEVICE, 'confirmed': False}},
    {'files_target': {'node_ref': 'node//other', 'device_id': 'node//other'}},
    {'user_mode': False}, {'update_control_capability': 'true'},
    {'update_control_capability': None},
])
def test_dispatch_rejects_forged_or_altered_update(setup, monkeypatch, change):
    req, _, _ = setup
    history = NS(get_claw_run=AsyncMock(return_value={'run_id':'run','workspace_id':'workspace','conversation_id':'c'}), get_local_task_correlation=AsyncMock(), create_oracle_mesh_dispatch=AsyncMock())
    req.app.state.history_store = history
    req.app.state.control_plane_identity_authority = NS(resolve_connector_owner_scope=AsyncMock(return_value={'account_ref':'account','workspace_ref':'workspace'}))
    monkeypatch.setattr(dispatch, '_channel_source', lambda r: NS(execution_mode=dispatch.EXECUTION_MODE_MESH))
    monkeypatch.setattr(dispatch, 'validate_established_scope', AsyncMock(return_value='unavailable'))
    kw = dict(command=routes.control_command(auto=True), wire={'run_id':'run','device_id':DEVICE,'confirmed':True},
              trusted_owner=(NS(session_id='s',tenant_id='tenant'),'alice','workspace'),
              files_target={'node_ref':DEVICE,'device_id':DEVICE}, user_mode=True,
              helper_update_control=True, update_control_capability=dispatch._UPDATE_CONTROL_CAPABILITY)
    kw.update(change)
    response = asyncio.run(dispatch.dispatch_oracle_mesh_command_intent(req, **kw))
    assert response.status_code != 200, response.body
    assert history.create_oracle_mesh_dispatch.await_count == 0
