"""#10034 n~z 열: 허가·세션·비밀·한도·보존 정리 실패에 한 줄 기록을 남긴다.

반환값과 동작은 바꾸지 않는다. 각 곳은 오류일 때 event/stage/exception/at
네 필드 한 줄만 남기고, 정상 경로에서는 아무것도 남기지 않는다.
"""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

from app import control_plane_identity_shadow as identity_shadow
from app import oracle_mesh_engine_auth as engine_auth
from app import password_rpc
from app import pc_work_context
from app import platform_admin_authority as admin_authority
from app import platform_model_authority as model_authority
from app import retention_purge
from app import session_revocation_guard as revocation_guard
from app import usage_exemption
from app import usage_gate
from app import worker_config

MARK = "private-body-marker"
USER = "usr_" + "a" * 32
NODE = "node//mesh-pc-01"
WORKSPACE = "ws_" + "b" * 16


def _records(caplog, logger_name):
    return [record for record in caplog.records if record.name == logger_name]


def _only_entry(caplog, logger_name, *, event, stage, exception):
    records = _records(caplog, logger_name)
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    message = records[0].getMessage()
    assert MARK not in message
    entry = json.loads(message)
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert (entry["event"], entry["stage"], entry["exception"]) == (event, stage, exception)
    return entry


async def _broken(*args, **kwargs):
    raise RuntimeError(MARK)


# --- A: platform admin stored role read -------------------------------------------------


class _RoleStore:
    def __init__(self, role=None):
        self.role = role

    async def role_for(self, user_id):
        if self.role is None:
            raise RuntimeError(MARK)
        return self.role


async def test_platform_admin_stored_role_failure_logs_and_returns_none(caplog):
    authority = admin_authority.PlatformAdminAuthority(
        role_store=_RoleStore(), legacy_model_admin=None, legacy_b66_admin=None)
    logger_name = admin_authority._LOG.name
    with caplog.at_level(logging.WARNING, logger=logger_name):
        assert await authority._stored_role(USER) is None
    entry = _only_entry(caplog, logger_name, event="platform_admin_authority",
                        stage="stored_role", exception="RuntimeError")
    assert entry["at"].endswith(":role_for")


async def test_platform_admin_stored_role_success_stays_silent(caplog):
    authority = admin_authority.PlatformAdminAuthority(
        role_store=_RoleStore("ADMIN"), legacy_model_admin=None, legacy_b66_admin=None)
    logger_name = admin_authority._LOG.name
    with caplog.at_level(logging.WARNING, logger=logger_name):
        assert await authority._stored_role(USER) == "ADMIN"
    assert _records(caplog, logger_name) == []


# --- A: platform model admin member-store check -----------------------------------------


def _model_request(verify):
    store = SimpleNamespace(is_google_admin=verify)
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        b66_member_admin_store=store)))


async def test_platform_model_admin_store_failure_logs_and_returns_false(monkeypatch, caplog):
    async def not_admin(*, user_id):
        return False

    monkeypatch.setattr(model_authority, "platform_authority_for",
                        lambda request: SimpleNamespace(is_global_model_admin=not_admin))
    logger_name = model_authority._LOG.name
    with caplog.at_level(logging.WARNING, logger=logger_name):
        assert await model_authority._is_model_admin_fresh(
            _model_request(_broken), USER) is False
    entry = _only_entry(caplog, logger_name, event="platform_model_authority",
                        stage="is_model_admin_fresh_store", exception="RuntimeError")
    assert entry["at"].endswith(":_broken")


async def test_platform_model_admin_store_success_stays_silent(monkeypatch, caplog):
    async def not_admin(*, user_id):
        return False

    async def is_admin(user_id):
        return True

    monkeypatch.setattr(model_authority, "platform_authority_for",
                        lambda request: SimpleNamespace(is_global_model_admin=not_admin))
    logger_name = model_authority._LOG.name
    with caplog.at_level(logging.WARNING, logger=logger_name):
        assert await model_authority._is_model_admin_fresh(
            _model_request(is_admin), USER) is True
    assert _records(caplog, logger_name) == []


# --- A: password RPC failed-attempt accounting ------------------------------------------


class _Credential:
    def __init__(self):
        self.user = SimpleNamespace(id=USER)
        self.password_hash = "stored-hash-value"
        self.failed_attempts = 0
        self.locked_until = None

    def __getitem__(self, key):
        return getattr(self, key)


class _RpcStore:
    async def find_password_credential(self, identifier):
        return _Credential()

    async def reset_password_failures(self, user_id):
        return None


async def _failure_window(*args, **kwargs):
    return SimpleNamespace(identifier_failures=0)


async def _password_rpc_setup(monkeypatch, *, password_ok, record):
    monkeypatch.setattr(password_rpc, "verify_password_async",
                        lambda password, stored: _answer_bool(password_ok))
    monkeypatch.setattr(password_rpc, "_is_locked", lambda credential, now: False)
    monkeypatch.setattr(password_rpc, "_identifier_failure_window", _failure_window)
    monkeypatch.setattr(password_rpc, "_password_lock_minutes", lambda count: 15)
    monkeypatch.setattr(password_rpc, "_has_expired_lock", lambda credential, now: False)
    from app import password_failure_count
    monkeypatch.setattr(password_failure_count, "record_failed_password_attempt", record)


async def _answer_bool(value):
    return value


async def test_password_rpc_failed_attempt_failure_logs_and_returns_401(monkeypatch, caplog):
    async def broken(*args, **kwargs):
        raise RuntimeError(MARK)

    await _password_rpc_setup(monkeypatch, password_ok=False, record=broken)
    logger_name = password_rpc._LOG.name
    with caplog.at_level(logging.WARNING, logger=logger_name):
        response = await password_rpc._verify_credentials(
            SimpleNamespace(), _RpcStore(), {"email": "user@example.test", "password": "x"})
    assert response.status_code == 401
    assert json.loads(response.body)["error"]["code"] == "invalid_credentials"
    entry = _only_entry(caplog, logger_name, event="password_rpc",
                        stage="record_failed_password_attempt", exception="RuntimeError")
    assert entry["at"].endswith(":broken")


async def test_password_rpc_failed_attempt_success_stays_silent(monkeypatch, caplog):
    recorded = []

    async def record(*args, **kwargs):
        recorded.append(args)

    await _password_rpc_setup(monkeypatch, password_ok=False, record=record)
    logger_name = password_rpc._LOG.name
    with caplog.at_level(logging.WARNING, logger=logger_name):
        response = await password_rpc._verify_credentials(
            SimpleNamespace(), _RpcStore(), {"email": "user@example.test", "password": "x"})
    assert response.status_code == 401
    assert len(recorded) == 1
    assert _records(caplog, logger_name) == []


# --- A: worker secret binding read -----------------------------------------------------


class _Binding:
    def __init__(self, value=None, error=None):
        self.value = value
        self.error = error

    async def get(self):
        if self.error is not None:
            raise self.error
        return self.value


async def test_worker_secret_binding_failure_logs_and_returns_none(caplog):
    logger_name = worker_config._LOG.name
    with caplog.at_level(logging.WARNING, logger=logger_name):
        assert await worker_config.resolve_secret_binding(
            {"TEST_BINDING": _Binding(error=RuntimeError(MARK))}, "TEST_BINDING") is None
    entry = _only_entry(caplog, logger_name, event="worker_config",
                        stage="resolve_secret_binding", exception="RuntimeError")
    assert entry["at"].endswith(":get")


async def test_worker_secret_binding_success_stays_silent(caplog):
    logger_name = worker_config._LOG.name
    with caplog.at_level(logging.WARNING, logger=logger_name):
        assert await worker_config.resolve_secret_binding(
            {"TEST_BINDING": _Binding(value="binding-value")}, "TEST_BINDING") == "binding-value"
    assert _records(caplog, logger_name) == []


# --- A: revoked persona-key session check ----------------------------------------------


class _PersonaStore:
    def __init__(self, error=None):
        self.error = error

    async def is_revoked(self, key_id):
        if self.error is not None:
            raise self.error
        return False


def _persona_session(monkeypatch, store):
    monkeypatch.setattr(revocation_guard, "decode_session_claims",
                        lambda settings, cookie: SimpleNamespace(persona_key_id="pkey_1"))
    monkeypatch.setattr(revocation_guard, "_session_cookie", lambda scope: "cookie-value")
    state = SimpleNamespace(persona_key_store=store)
    verdict = revocation_guard.SessionVerdict(
        authenticated=True, user_id=USER, reason="active")
    return state, verdict


async def test_persona_key_revoke_check_failure_logs_and_denies(monkeypatch, caplog):
    state, verdict = _persona_session(monkeypatch, _PersonaStore(RuntimeError(MARK)))
    logger_name = revocation_guard._LOG.name
    with caplog.at_level(logging.WARNING, logger=logger_name):
        result = await revocation_guard._end_revoked_persona_key_session(
            {}, state, object(), verdict)
    assert result == revocation_guard.SessionVerdict(
        authenticated=False, reason="unavailable")
    entry = _only_entry(caplog, logger_name, event="session_revocation_guard",
                        stage="end_revoked_persona_key_session", exception="RuntimeError")
    assert entry["at"].endswith(":is_revoked")


async def test_persona_key_revoke_check_success_stays_silent(monkeypatch, caplog):
    state, verdict = _persona_session(monkeypatch, _PersonaStore())
    logger_name = revocation_guard._LOG.name
    with caplog.at_level(logging.WARNING, logger=logger_name):
        assert await revocation_guard._end_revoked_persona_key_session(
            {}, state, object(), verdict) is verdict
    assert _records(caplog, logger_name) == []


# --- A: paired owner scope without subject ---------------------------------------------


async def _links(*args, **kwargs):
    return [{"user_id": USER, "mesh_node_id": NODE, "state": "active"}]


def _pairing_request(reader):
    store = SimpleNamespace(links_for_owner=reader)
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        pc_device_pairing_store=store)))


async def test_engine_paired_scope_failure_logs_and_returns_none(caplog):
    logger_name = engine_auth._LOG.name
    with caplog.at_level(logging.WARNING, logger=logger_name):
        result = await engine_auth._paired_scope_without_subject(
            _pairing_request(_broken), owner_id=USER, workspace_id=WORKSPACE,
            device_id=NODE, allowed=True)
    assert result is None
    entry = _only_entry(caplog, logger_name, event="oracle_mesh_engine_auth",
                        stage="paired_scope_without_subject", exception="RuntimeError")
    assert entry["at"].endswith(":_broken")


async def test_engine_paired_scope_success_stays_silent(caplog):
    logger_name = engine_auth._LOG.name
    with caplog.at_level(logging.WARNING, logger=logger_name):
        result = await engine_auth._paired_scope_without_subject(
            _pairing_request(_links), owner_id=USER, workspace_id=WORKSPACE,
            device_id=NODE, allowed=True)
    assert result == {"account_ref": USER, "workspace_ref": WORKSPACE}
    assert _records(caplog, logger_name) == []


# --- A: owner session resolution -------------------------------------------------------


def _owner_request():
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        identity_shadow_store=object(),
        control_plane_identity_authority=object(),
    )))


async def test_owner_session_failure_logs_and_returns_no_workspace(monkeypatch, caplog):
    monkeypatch.setattr(identity_shadow, "resolve_refreshed_session", _broken)
    logger_name = pc_work_context._LOG.name
    with caplog.at_level(logging.WARNING, logger=logger_name):
        assert await pc_work_context._resolve_owner_session(_owner_request(), USER) == (None, None)
    entry = _only_entry(caplog, logger_name, event="pc_work_context",
                        stage="resolve_owner_session", exception="RuntimeError")
    assert entry["at"].endswith(":_broken")


async def test_owner_session_success_stays_silent(monkeypatch, caplog):
    session = SimpleNamespace(tenant_id=WORKSPACE)

    async def resolve(*args, **kwargs):
        return session

    monkeypatch.setattr(identity_shadow, "resolve_refreshed_session", resolve)
    logger_name = pc_work_context._LOG.name
    with caplog.at_level(logging.WARNING, logger=logger_name):
        result = await pc_work_context._resolve_owner_session(_owner_request(), USER)
    assert result == (WORKSPACE, session)
    assert _records(caplog, logger_name) == []


# --- A/payment: AI tester exemption read ------------------------------------------------


class _ExemptionDb:
    def __init__(self, row=None, error=None):
        self.row = row
        self.error = error

    def prepare(self, sql):
        if self.error is not None:
            raise self.error
        return self

    def bind(self, user_id):
        return self

    async def first(self):
        return self.row


async def test_usage_exemption_tester_read_failure_logs_and_returns_false(caplog):
    logger_name = usage_exemption._LOG.name
    with caplog.at_level(logging.WARNING, logger=logger_name):
        assert await usage_exemption._is_ai_tester(
            _ExemptionDb(error=RuntimeError(MARK)), USER) is False
    entry = _only_entry(caplog, logger_name, event="usage_exemption",
                        stage="is_ai_tester", exception="RuntimeError")
    assert entry["at"].endswith(":prepare")


async def test_usage_exemption_tester_read_success_stays_silent(caplog):
    logger_name = usage_exemption._LOG.name
    with caplog.at_level(logging.WARNING, logger=logger_name):
        assert await usage_exemption._is_ai_tester(
            _ExemptionDb(row={"ai_tester": 1}), USER) is True
    assert _records(caplog, logger_name) == []


# --- payment: usage-gate exemption check -----------------------------------------------


async def test_usage_gate_exempt_check_failure_logs_and_returns_false(caplog):
    gate = usage_gate.UsageGate(SimpleNamespace(), None, exempt_check=_broken)
    logger_name = usage_gate._LOG.name
    with caplog.at_level(logging.WARNING, logger=logger_name):
        assert await gate._is_exempt(USER) is False
    entry = _only_entry(caplog, logger_name, event="usage_gate",
                        stage="is_exempt", exception="RuntimeError")
    assert entry["at"].endswith(":_broken")


async def test_usage_gate_exempt_check_success_stays_silent(caplog):
    async def exempt(user_id):
        return True

    gate = usage_gate.UsageGate(SimpleNamespace(), None, exempt_check=exempt)
    logger_name = usage_gate._LOG.name
    with caplog.at_level(logging.WARNING, logger=logger_name):
        assert await gate._is_exempt(USER) is True
    assert _records(caplog, logger_name) == []


# --- deletion: retention purge pass -----------------------------------------------------


def test_retention_purge_failure_logs_and_returns_error_line(monkeypatch, caplog):
    async def broken(env, *, dry_run):
        raise RuntimeError(MARK)

    monkeypatch.setattr(retention_purge, "_entry_mode", lambda env: None)
    monkeypatch.setattr(retention_purge, "disabled_from_env", lambda env: False)
    monkeypatch.setattr(retention_purge, "_run_once_async", broken)
    logger_name = retention_purge._LOG.name
    with caplog.at_level(logging.WARNING, logger=logger_name):
        result = retention_purge.run_once({}, dry_run=True)
    assert result == retention_purge.STATUS_PREFIX + "ERROR reason=retention_purge_failed"
    entry = _only_entry(caplog, logger_name, event="retention_purge",
                        stage="run_once", exception="RuntimeError")
    assert entry["at"].endswith(":broken")


def test_retention_purge_success_stays_silent(monkeypatch, caplog):
    async def ok(env, *, dry_run):
        return retention_purge.STATUS_PREFIX + "ok detail={}"

    monkeypatch.setattr(retention_purge, "_entry_mode", lambda env: None)
    monkeypatch.setattr(retention_purge, "disabled_from_env", lambda env: False)
    monkeypatch.setattr(retention_purge, "_run_once_async", ok)
    logger_name = retention_purge._LOG.name
    with caplog.at_level(logging.WARNING, logger=logger_name):
        result = retention_purge.run_once({}, dry_run=True)
    assert result == retention_purge.STATUS_PREFIX + "ok detail={}"
    assert _records(caplog, logger_name) == []
