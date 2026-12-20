"""#9377 후속: 페르소나 키 로그인도 정식 B54 세션을 받는다.

대표 결정(12-03): 키 세션에서 막는 것은 비밀번호 바꾸기·탈퇴·결제 셋뿐,
나머지는 회원과 같다. 키 로그인은 B62 세션만 만들고 B54 세션을 만들지 않아
PC 길이 authority_unreadable 로 닫히던 결함을 잡는다.
"""
from __future__ import annotations

import asyncio
import json
import secrets
from datetime import datetime, timezone
from types import SimpleNamespace

from starlette.requests import Request
from starlette.responses import JSONResponse

from app.auth import SESSION_COOKIE, decode_session_claims
from app.auth_abuse import AuthAbuseGate, InMemoryAuthAbuseStore
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.ops_audit_store import OpsAuditStore
from _support.ops_audit_helpers import AdminAuthority, OTHER, OWNER, database
from _support.pc_recovery_pairing import active_owner_pairing
from sid_session_helper import sid_session_token

BASE = 'https://chat.example.test'
SETTINGS = Settings(auth_mode='password', public_base_url=BASE,
                    session_secret=secrets.token_urlsafe(32),
                    password_rpc_secret=secrets.token_urlsafe(32),
                    auth_admin_secret=secrets.token_urlsafe(32))
AI = 'usr_' + 'c' * 32
ADMIN, MEMBER = OTHER, OWNER
LOGIN_PATH = '/api/auth/persona-key'
ADMIN_PATH = '/api/admin/persona-keys'
FORBIDDEN_IN_KEY_SESSION = 'persona_key_session_forbidden'

SUBJECT = 'sub_' + 'b' * 32
TENANT = 'tenant_' + 'd' * 32
ACCOUNT = 'account-oracle-1'
WORKSPACE = 'connector-ws-1'
DEVICE = 'device-oracle-1'
NODE = 'wYx8HR9Ou4C96Ys63dY8lYktUiTPf7PwRM8lclcOvW3V4KTM1Auk@Dd2cdXxSOwp'
FILE_PATH = 'C:\\Users\\limone\\AppData\\Local\\Padiem\\MeshCentralTrial\\meshcentral-padiem-trial.txt'
CHANNEL_SECRET = 'u' * 32
RUN = 'run-command-persona-key'
CONVERSATION = 'chat_' + 'b' * 32
PASSWORD_USERNAME = 'fixture@example.test'


def _routes():
    from app import persona_key_routes
    return persona_key_routes


async def _none(*_args, **_kwargs):
    return None


class FakeAuthority:
    """B62/B54 bridge authority double with one shared canonical subject."""

    def __init__(self):
        self.link_calls = []
        self.establish_calls = []
        self.sessions = {}
        self.current = {}
        self._seq = 0

    async def resolve_or_create_product_link(
        self, *, product_id, product_user_id, auth_provider, provider_subject,
    ):
        from padiem_control_plane import IdentityLinkState, ProductIdentityLink
        self.link_calls.append(dict(
            product_id=product_id, product_user_id=product_user_id,
            auth_provider=auth_provider, provider_subject=provider_subject))
        return ProductIdentityLink(
            product_id=product_id, product_user_id=product_user_id,
            canonical_subject_id=SUBJECT, state=IdentityLinkState.ACTIVE)

    async def resolve_active_memberships(self, *, canonical_subject_id):
        assert canonical_subject_id == SUBJECT
        return (TENANT,)

    async def resolve_active_tenant_membership(
        self, *, tenant_id, canonical_subject_id, now,
    ):
        from padiem_control_plane.tenants import (
            TenantMembership, TenantMembershipRole, TenantMembershipState)
        return TenantMembership(
            tenant_id=tenant_id, canonical_subject_id=canonical_subject_id,
            state=TenantMembershipState.ACTIVE, role=TenantMembershipRole.OWNER)

    async def establish_auth_session(
        self, *, product_id, subject, authenticated_at, not_after,
    ):
        from padiem_control_plane import AuthSessionSnapshot, AuthSessionState
        self._seq += 1
        snapshot = AuthSessionSnapshot(
            session_id=f'sess_{product_id}_{self._seq}', product_id=product_id,
            subject=subject, issued_at=authenticated_at, expires_at=not_after,
            state=AuthSessionState.ACTIVE, revision=1, tenant_id=TENANT)
        self.sessions[snapshot.session_id] = snapshot
        self.current[(product_id, subject.subject_id)] = snapshot
        self.establish_calls.append(dict(
            product_id=product_id, session_id=snapshot.session_id))
        return snapshot

    async def resolve_current_auth_session(self, *, product_id, product_user_id):
        return self.current.get((product_id, SUBJECT))

    async def resolve_auth_session(self, *, session_id):
        return self.sessions.get(session_id)

    async def resolve_connector_owner_scope(self, *, session_id):
        if session_id not in self.sessions:
            return None
        return {'account_ref': ACCOUNT, 'workspace_ref': WORKSPACE}


class ShadowStore:
    def __init__(self):
        self.records = {}

    async def save_projection(self, bridged):
        self.records[bridged.product_user_id] = bridged

    async def load_projection(self, product_user_id):
        bridged = self.records.get(product_user_id)
        if bridged is None:
            return None
        session = bridged.auth_session
        return SimpleNamespace(
            product_user_id=bridged.product_user_id,
            canonical_subject_id=bridged.canonical_subject.subject_id,
            auth_session_id=session.session_id,
            session_revision=session.revision,
            session_state=session.state.value,
            session_expires_at=session.expires_at,
            observed_at=datetime.now(timezone.utc))


class World:
    def __init__(self, *, password_account=False):
        from app.persona_key_store import PersonaKeyStore
        self.db, _ = database(full=True)
        self.add_account(AI, name='시험 고객', ai_customer=True)
        if password_account:
            self.db.execute(
                "INSERT INTO password_credentials "
                "(user_id,username,password_hash,failed_attempts,locked_until,created_at,updated_at)"
                " VALUES (?,?,?,0,NULL,?,?)",
                (AI, PASSWORD_USERNAME, 'irrelevant-fixture-hash', '2026-12-05', '2026-12-05'))
        adapter = SqliteD1(self.db)
        self.keys = PersonaKeyStore(adapter)
        self.audit = OpsAuditStore(adapter)
        self.gate = AuthAbuseGate(SETTINGS, InMemoryAuthAbuseStore())
        self.authority = FakeAuthority()
        self.shadow = ShadowStore()
        self.history = SimpleNamespace(
            register_password_user=_none, find_password_credential=_none,
            find_password_credential_by_user_id=_none, update_password_credential=_none,
            record_password_failure=_none, reset_password_failures=_none)

    def add_account(self, user_id, *, name='', ai_customer=False):
        self.db.execute(
            "INSERT INTO users (id,auth_provider,provider_subject,email,display_name,"
            "picture_url,created_at,updated_at) VALUES (?,'google',?,'fixture@example.test',?,'','','')",
            (user_id, user_id, name))
        self.db.execute('UPDATE users SET ai_tester=? WHERE id=?', (1 if ai_customer else 0, user_id))

    async def confirm_email(self, **_kwargs):
        return SimpleNamespace(status_code=200, json=lambda: {'ok': True, 'updated': 0})

    def state(self, **extra):
        state = dict(
            settings=SETTINGS, history_store=self.history, persona_key_store=self.keys,
            ops_audit_store=self.audit, central_model_admin_authorizer=AdminAuthority(),
            auth_abuse_gate=self.gate,
            persona_email_confirmation_transport=self.confirm_email,
            control_plane_identity_authority=self.authority,
            identity_shadow_store=self.shadow,
            connector_enrollment_browser_csrf=SimpleNamespace(verify=lambda request: True))
        state.update(extra)
        return SimpleNamespace(**state)

    def request(self, *, path, method='POST', body=None, user=None, cookie=None,
                ip='203.0.113.7', key_id='', state=None):
        headers = [(b'content-type', b'application/json'), (b'origin', BASE.encode())]
        if ip:
            headers.append((b'cf-connecting-ip', ip.encode()))
        token = cookie or (sid_session_token(SETTINGS, user) if user else None)
        if token:
            headers.append((b'cookie', (SESSION_COOKIE + '=' + token).encode()))
        data = json.dumps(body if body is not None else {}).encode()

        async def receive():
            return {'type': 'http.request', 'body': data, 'more_body': False}
        return Request({'type': 'http', 'method': method, 'path': path, 'query_string': b'',
                        'headers': headers, 'app': SimpleNamespace(state=state or self.state()),
                        'path_params': {'key_id': key_id}}, receive)


def payload(response):
    return json.loads(response.body)


def _session_cookie(response):
    found = [raw.decode() for name, raw in response.raw_headers
             if name == b'set-cookie' and raw.startswith(SESSION_COOKIE.encode() + b'=')]
    assert len(found) == 1
    return found[0].split(';', 1)[0].split('=', 1)[1]


async def _issue(world, account=AI, user=ADMIN):
    response = await _routes().admin_persona_keys_issue(
        world.request(path=ADMIN_PATH, user=user,
                      body={'account_id': account, 'label': 'b54 session test'}))
    return payload(response)


async def _login(world, key):
    return await _routes().persona_key_login(world.request(
        path=LOGIN_PATH, body={'key': key}))


async def _revoke(world, key_id, user=ADMIN):
    return await _routes().admin_persona_keys_revoke(world.request(
        path=f'{ADMIN_PATH}/{key_id}/revoke', user=user, key_id=key_id))


async def _guarded_user(world, token):
    from app.auth_routes import current_user_id
    from app.session_revocation_guard import SessionRevocationGuardMiddleware
    seen = {}

    async def inner(scope, receive, send):
        seen['user'] = current_user_id(Request(scope, receive))
        await JSONResponse({})(scope, receive, send)

    async def receive():
        return {'type': 'http.request', 'body': b'', 'more_body': False}

    async def send(_message):
        return None
    scope = {'type': 'http', 'method': 'GET', 'path': '/api/chat/feedback', 'query_string': b'',
             'headers': [(b'cookie', f'{SESSION_COOKIE}={token}'.encode())],
             'app': SimpleNamespace(state=world.state())}
    await SessionRevocationGuardMiddleware(inner)(scope, receive, send)
    assert 'user' in seen
    return seen['user']


def test_key_login_password_account_creates_b54_session(monkeypatch):
    world = World(password_account=True)
    try:
        async def run():
            issued = await _issue(world)
            response = await _login(world, issued['key'])
            assert response.status_code == 200
            b54 = world.authority.current.get(('b54-padiem-claw', SUBJECT))
            assert b54 is not None and b54.product_id == 'b54-padiem-claw'
            assert b54.tenant_id == TENANT
            b54_links = [c for c in world.authority.link_calls
                         if c['product_id'] == 'b54-padiem-claw']
            assert b54_links == [{
                'product_id': 'b54-padiem-claw', 'product_user_id': AI,
                'auth_provider': 'password', 'provider_subject': PASSWORD_USERNAME}]
            token = _session_cookie(response)
            claims = decode_session_claims(SETTINGS, token)
            assert claims is not None and claims.user_id == AI
            assert claims.persona_key_id == issued['persona_key']['id']
        asyncio.run(run())
    finally:
        world.db.close()


def test_key_login_google_account_uses_stored_google_subject(monkeypatch):
    world = World(password_account=False)
    try:
        async def run():
            world.db.execute(
                "UPDATE users SET provider_subject=? WHERE id=?",
                ('google-subject-123', AI))
            issued = await _issue(world)
            response = await _login(world, issued['key'])
            assert response.status_code == 200
            b54_links = [c for c in world.authority.link_calls
                         if c['product_id'] == 'b54-padiem-claw']
            assert b54_links[0]['auth_provider'] == 'google'
            assert b54_links[0]['provider_subject'] == 'google-subject-123'
            assert ('b54-padiem-claw', SUBJECT) in world.authority.current
        asyncio.run(run())
    finally:
        world.db.close()


def _pc_request(world, token, path='/api/orchestration'):
    headers = [(b'cookie', f'{SESSION_COOKIE}={token}'.encode())]

    async def receive():
        return {'type': 'http.request', 'body': b'', 'more_body': False}
    return Request({'type': 'http', 'method': 'POST', 'path': path,
                    'query_string': b'', 'headers': headers,
                    'app': SimpleNamespace(state=world.state())}, receive)


def test_key_login_opens_pc_lane_with_b54_session(monkeypatch):
    import app.chat_pc_drive as lane
    import app.pc_work_context as pc_work_context
    from app.pc_work_context import (
        PcExecutionTarget, PcWorkContext, PcWorkDevice,
        SAVED_SELECTION_SELECTED)

    world = World(password_account=True)
    try:
        async def run():
            issued = await _issue(world)
            token = _session_cookie(await _login(world, issued['key']))

            async def selection(request, *, owner_id, workspace_id):
                return SimpleNamespace(status=SAVED_SELECTION_SELECTED, device_id=DEVICE)

            async def linked(request, uid):
                return []

            context = PcWorkContext(
                broker_status='ready',
                devices=(PcWorkDevice(DEVICE, None, 'CONNECTED', True),),
                execution=PcExecutionTarget(status='ready', device_id=DEVICE),
                mapping='confirmed', selected_device_id=None,
                saved_selection_status=SAVED_SELECTION_SELECTED)

            async def resolve_context(request, **kwargs):
                return context

            async def grant(*args, **kwargs):
                return True

            async def no_files_target(*args, **kwargs):
                return None, 'unavailable'

            async def memory(request, uid):
                return TENANT

            monkeypatch.setattr(pc_work_context, 'read_saved_device_selection', selection)
            monkeypatch.setattr(pc_work_context, 'linked_pc_targets', linked)
            monkeypatch.setattr(pc_work_context, 'resolve_pc_work_context', resolve_context)
            monkeypatch.setattr(lane, '_check_mesh_grant', grant)
            monkeypatch.setattr('app.oracle_mesh_read_return_routes._engine_pc_files_target',
                                no_files_target)
            monkeypatch.setattr('app.claw_memory_routes._resolve_memory_workspace', memory)

            request = _pc_request(world, token)
            result = await lane.resolve_chat_pc_stream_context(
                request, uid=AI, requested_device_id=DEVICE,
                user_text='내 PC에서 `whoami` 실행해')
            assert result is not None
            assert result['pc_tools']['device_id'] == DEVICE
            assert getattr(request.state, 'pc_lane_closed', None) is None
        asyncio.run(run())
    finally:
        world.db.close()


class DispatchHistory:
    def __init__(self):
        self.rows = {}
        self._seq = 0

    async def get_claw_run(self, user_id, run_id):
        if user_id != AI or run_id != RUN:
            return None
        return {'run_id': RUN, 'conversation_id': CONVERSATION,
                'workspace_id': TENANT, 'status': 'waiting'}

    async def get_local_task_correlation(self, user_id, run_id):
        return None

    async def create_oracle_mesh_dispatch(self, **fields):
        self._seq += 1
        dispatch_id = f'dsp-{self._seq}'
        row = {**fields, 'dispatch_id': dispatch_id, 'state': 'pending'}
        self.rows[dispatch_id] = row
        return dict(row)


def _dispatch_mapping():
    return [{
        'account_ref': ACCOUNT, 'device_id': DEVICE, 'node_ref': NODE,
        'root_ref': 'meshcentral_private_trial',
        'path_relative': 'meshcentral-padiem-trial.txt',
        'file_path': FILE_PATH, 'command_exec': True,
    }]


def test_key_login_session_creates_command_dispatch(monkeypatch):
    from app import oracle_mesh_dispatch as mesh_dispatch
    from app import oracle_mesh_read_return_routes as mesh_routes

    world = World(password_account=True)
    try:
        async def run():
            issued = await _issue(world)
            login = await _login(world, issued['key'])
            assert login.status_code == 200
            token = _session_cookie(login)

            history = DispatchHistory()
            source = mesh_routes.build_oracle_mesh_return_source(
                _dispatch_mapping(), CHANNEL_SECRET, mesh_routes.EXECUTION_MODE_MESH)
            assert source is not None
            state = world.state(
                history_store=history, oracle_mesh_return_source=source,
                pc_device_pairing_store=active_owner_pairing(AI, DEVICE))

            async def memory(request, uid):
                return TENANT
            monkeypatch.setattr(mesh_dispatch, '_resolve_memory_workspace', memory)
            monkeypatch.setattr('app.claw_memory_routes._resolve_memory_workspace', memory)

            request = world.request(
                path='/api/oracle/mesh/command', cookie=token, state=state)
            wire = {'run_id': RUN, 'device_id': DEVICE, 'confirmed': True}
            response = await mesh_routes.dispatch_oracle_mesh_command_intent(
                request, command='whoami', wire=wire)
            assert response.status_code == 200, response.body
            body = payload(response)
            row = history.rows[body['dispatch']['dispatch_id']]
            assert row['kind'] == 'command' and row['command_text'] == 'whoami'
            assert row['user_id'] == AI
        asyncio.run(run())
    finally:
        world.db.close()


def test_b54_failure_does_not_fail_completed_key_login():
    world = World(password_account=True)
    try:
        async def run():
            issued = await _issue(world)
            original = world.authority.resolve_or_create_product_link

            async def link(**kwargs):
                if kwargs.get('product_id') == 'b54-padiem-claw':
                    raise RuntimeError('b54 down')
                return await original(**kwargs)
            world.authority.resolve_or_create_product_link = link
            response = await _login(world, issued['key'])
            assert response.status_code == 200
            token = _session_cookie(response)
            claims = decode_session_claims(SETTINGS, token)
            assert claims is not None and claims.user_id == AI
            assert claims.persona_key_id == issued['persona_key']['id']
            assert ('b54-padiem-claw', SUBJECT) not in world.authority.current
        asyncio.run(run())
    finally:
        world.db.close()


def test_key_session_still_blocks_three_actions_and_ends_on_revoke():
    from app.account_deletion import account_delete, shared_account_delete
    from app.auth_routes import password_change
    from app.persona_key_session import refuse_in_persona_key_session

    world = World(password_account=True)
    try:
        async def run():
            issued = await _issue(world)
            token = _session_cookie(await _login(world, issued['key']))
            targets = (
                (password_change, '/api/auth/password/change',
                 {'current_password': 'a', 'new_password': 'b'}),
                (account_delete, '/api/account/delete', {'confirm': 'fixture@example.test'}),
                (shared_account_delete, '/api/account/shared-delete',
                 {'confirm': 'fixture@example.test'}),
            )
            for handler, path, body in targets:
                refused = await handler(world.request(path=path, cookie=token, body=body))
                assert refused.status_code == 403
                assert payload(refused)['error']['code'] == FORBIDDEN_IN_KEY_SESSION
            refused = refuse_in_persona_key_session(
                world.request(path='/api/payment', cookie=token))
            assert refused.status_code == 403
            assert payload(refused)['error']['code'] == FORBIDDEN_IN_KEY_SESSION
            assert await _guarded_user(world, token) == AI
            assert (await _revoke(world, issued['persona_key']['id'])).status_code == 200
            assert await _guarded_user(world, token) is None
        asyncio.run(run())
    finally:
        world.db.close()
