"""#10034 chat remaining batch 10: swallowed failures at ten risky sites log kind and place.

Each site keeps its answer (a refusal stays a refusal, a fallback stays a fallback).
For every site the failure path leaves exactly one log line with the exception kind and
place, and the normal path leaves none.
"""
from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

from starlette.requests import Request

from app import account_deletion
from app import android_auth_routes
from app import auth_shadow_verify
from app import auth_validation_cache
from app import b66_admin_routes
from app import config
from app import mcp_oauth
from app import password_rpc
from app import session_revocation_guard
from app import shared_auth_compare_routes
from app import shared_login_flow
from app import usage_gate
from _support.account_deletion import (
    BASE,
    DELETER_EMAIL,
    PASSWORD_RPC_SECRET,
    _signed_internal_delete_call,
    build_app,
    call,
    seed_db,
    token_for,
)
from _support.swallowed_failure_evidence import (
    BODY,
    USER,
    assert_silent,
    broken,
    broken_sync,
    only_entry,
    request_stub,
    returns,
    returns_value,
)

ACCOUNT_LOG = account_deletion._LOG.name


def _body(response):
    return json.loads(response.body)


# --- 1. account_deletion._account_delete_impl: subject lookup -------------------------

def _attach_auth_cache(app, db):
    if getattr(app.state, "auth_validation_cache", None) is None:
        app.state.auth_validation_cache = auth_validation_cache.SqliteAuthValidationCache(db)
    return app


def _post_account_delete(monkeypatch):
    db, accounts = seed_db()
    uid = accounts["deleter"]
    app, settings = build_app(db)
    _attach_auth_cache(app, db)
    return db, uid, lambda: call(
        app, settings, "POST", "/api/account/delete",
        token=token_for(settings, uid), body={"confirm": DELETER_EMAIL}, origin=BASE)


def _user_row(db, uid):
    return db.conn.execute("SELECT id FROM users WHERE id = ?", (uid,)).fetchone()


def test_account_delete_subject_lookup_failure_logs(monkeypatch, caplog):
    db, uid, post = _post_account_delete(monkeypatch)
    monkeypatch.setattr(account_deletion, "_account_link_subjects", broken)
    with caplog.at_level(logging.WARNING, logger=ACCOUNT_LOG):
        response = post()
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "account_delete_unavailable"
    assert _user_row(db, uid) is not None
    entry = only_entry(
        caplog, ACCOUNT_LOG, event="account_deletion", stage="account_delete_subject_lookup")
    assert entry["at"].endswith(":broken")


def test_account_delete_subject_lookup_success_is_silent(monkeypatch, caplog):
    db, uid, post = _post_account_delete(monkeypatch)
    with caplog.at_level(logging.WARNING, logger=ACCOUNT_LOG):
        response = post()
    assert response.status_code == 200, response.text
    assert _user_row(db, uid) is None
    assert_silent(caplog, ACCOUNT_LOG)


# --- 2. account_deletion.chat_account_delete_rpc: replay record -----------------------

def _rpc_delete(db, uid):
    app, _ = build_app(db, password_rpc_secret=PASSWORD_RPC_SECRET)
    _attach_auth_cache(app, db)
    return _signed_internal_delete_call(app, {"product_user_id": uid})


def test_chat_rpc_consume_service_id_failure_logs(monkeypatch, caplog):
    db, accounts = seed_db()
    uid = accounts["deleter"]
    monkeypatch.setattr(password_rpc, "_consume_service_id", broken)
    with caplog.at_level(logging.WARNING, logger=ACCOUNT_LOG):
        response = _rpc_delete(db, uid)
    assert response.status_code == 503
    assert response.json() == {"error": {"code": "account_delete_unavailable"}}
    assert _user_row(db, uid) is not None
    entry = only_entry(
        caplog, ACCOUNT_LOG, event="account_deletion", stage="chat_rpc_consume_service_id")
    assert entry["at"].endswith(":broken")


def test_chat_rpc_consume_service_id_success_is_silent(caplog):
    db, accounts = seed_db()
    uid = accounts["deleter"]
    with caplog.at_level(logging.WARNING, logger=ACCOUNT_LOG):
        response = _rpc_delete(db, uid)
    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True, "deleted": True, "already_deleted": False}
    assert _user_row(db, uid) is None
    assert_silent(caplog, ACCOUNT_LOG)


# --- 3. android_auth_routes.android_handoff_create ------------------------------------

class _HandoffStore:
    def __init__(self, error=None):
        self.error = error
        self.created = []

    async def create(self, **kwargs):
        if self.error is not None:
            raise self.error
        self.created.append(kwargs)


def _android_request(store):
    settings = SimpleNamespace(session_secret="synthetic-session-secret-0123456789abcdef")
    oauth = SimpleNamespace(authorization_url=lambda state: "https://login.example.test/?s=" + state)
    return request_stub(method="POST", state=SimpleNamespace(
        settings=settings, android_handoff_store=store, google_oauth=oauth))


def test_android_handoff_create_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(
        android_auth_routes, "create_android_handoff_state", lambda settings, hid: "state-1")
    store = _HandoffStore(error=RuntimeError(BODY))
    log = android_auth_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = asyncio.run(android_auth_routes.android_handoff_create(
            _android_request(store)))
    assert response.status_code == 503
    assert _body(response)["error"]["code"] == "android_handoff_unavailable"
    entry = only_entry(
        caplog, log, event="android_auth_routes", stage="android_handoff_create")
    assert entry["at"].endswith(":create")


def test_android_handoff_create_success_is_silent(monkeypatch, caplog):
    monkeypatch.setattr(
        android_auth_routes, "create_android_handoff_state", lambda settings, hid: "state-1")
    store = _HandoffStore()
    log = android_auth_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = asyncio.run(android_auth_routes.android_handoff_create(
            _android_request(store)))
    assert response.status_code == 200
    assert _body(response)["handoff_id"].startswith("aho_")
    assert len(store.created) == 1
    assert_silent(caplog, log)


# --- 4. auth_shadow_verify._schedule_jwks_refresh._run --------------------------------

class _InlineThread:
    def __init__(self, target=None, **kwargs):
        self._target = target

    def start(self):
        self._target()


def _refresh_inline(monkeypatch, keys):
    monkeypatch.setattr(auth_shadow_verify, "BACKGROUND_REFRESH_ENABLED", True)
    monkeypatch.setattr(auth_shadow_verify.threading, "Thread", _InlineThread)
    auth_shadow_verify.reset_jwks_refresh_for_tests()
    try:
        return auth_shadow_verify._schedule_jwks_refresh(
            SimpleNamespace(_keys=keys), now=1_000_000.0)
    finally:
        auth_shadow_verify.reset_jwks_refresh_for_tests()


def test_jwks_refresh_thread_failure_logs(monkeypatch, caplog):
    log = auth_shadow_verify._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        assert _refresh_inline(monkeypatch, broken_sync) is True
    entry = only_entry(
        caplog, log, event="auth_shadow_verify", stage="jwks_refresh_thread")
    assert entry["at"].endswith(":broken_sync")


def test_jwks_refresh_thread_success_is_silent(monkeypatch, caplog):
    log = auth_shadow_verify._LOG.name
    seen = []
    with caplog.at_level(logging.WARNING, logger=log):
        assert _refresh_inline(monkeypatch, lambda refresh: seen.append(refresh)) is True
    assert seen == [True]
    assert_silent(caplog, log)


# --- 5. session_revocation_guard.SessionRevocationGuardMiddleware.__call__ ------------

def _run_guard(monkeypatch, shadow):
    monkeypatch.setattr(auth_shadow_verify, "run_shadow_compare", shadow)
    reached = []

    async def downstream(scope, receive, send):
        reached.append(scope["path"])

    guard = session_revocation_guard.SessionRevocationGuardMiddleware(downstream)
    guard.resolve_verdict = returns(None)
    scope = {
        "type": "http", "path": "/synthetic", "headers": [],
        "app": SimpleNamespace(state=SimpleNamespace(settings=None)),
    }
    asyncio.run(guard(scope, returns(None), returns(None)))
    return reached


def test_guard_shadow_compare_failure_logs_and_request_still_passes(monkeypatch, caplog):
    log = session_revocation_guard._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        reached = _run_guard(monkeypatch, broken_sync)
    assert reached == ["/synthetic"]
    entry = only_entry(
        caplog, log, event="session_revocation_guard", stage="shadow_compare")
    assert entry["at"].endswith(":broken_sync")


def test_guard_shadow_compare_success_is_silent(monkeypatch, caplog):
    log = session_revocation_guard._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        reached = _run_guard(monkeypatch, returns_value(None))
    assert reached == ["/synthetic"]
    assert_silent(caplog, log)


# --- 6. shared_login_flow.SharedLoginFlow.logout --------------------------------------

LOGIN_BASE = "https://chat.example.test"


def _logout(monkeypatch, record):
    monkeypatch.setattr(config, "session_local_verify_enabled", lambda settings=None: True)
    monkeypatch.setattr(
        session_revocation_guard, "verify_access_cookie_for_revocation",
        returns({"sessionId": "sid-synthetic"}))
    monkeypatch.setattr(auth_validation_cache, "record_auth_revocation", record)
    flow = object.__new__(shared_login_flow.SharedLoginFlow)
    flow.public_base_url = LOGIN_BASE
    flow.allowed_origins = (LOGIN_BASE,)
    flow.auth = None
    request = Request({
        "type": "http", "method": "POST", "path": "/auth/shared/logout",
        "headers": [(b"origin", LOGIN_BASE.encode())],
    })
    return asyncio.run(flow.logout(request))


def test_logout_record_auth_revocation_failure_logs(monkeypatch, caplog):
    log = shared_login_flow.logger.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = _logout(monkeypatch, broken)
    assert response.status_code == 503
    assert _body(response) == {"error": "authentication_unavailable"}
    entry = only_entry(
        caplog, log, event="shared_login_flow", stage="logout_record_auth_revocation")
    assert entry["at"].endswith(":broken")


def test_logout_record_auth_revocation_success_is_silent(monkeypatch, caplog):
    log = shared_login_flow.logger.name
    recorded = []

    async def record(request, **kwargs):
        recorded.append(kwargs["session_ids"])

    with caplog.at_level(logging.WARNING, logger=log):
        response = _logout(monkeypatch, record)
    assert response.status_code == 200
    assert recorded == [("sid-synthetic",)]
    assert_silent(caplog, log)


# --- 7. shared_auth_compare_routes.comparison_routes.compare --------------------------

def _compare(comparator):
    routes = shared_auth_compare_routes.comparison_routes(
        enabled=True, operator_guard=returns_value(True),
        complete_flow=returns_value("synthetic-code"), comparator=comparator)
    return asyncio.run(routes[0].endpoint(request_stub(method="POST")))


def test_compare_failure_logs_and_answers_unknown(caplog):
    log = shared_auth_compare_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = _compare(broken)
    assert response.status_code == 200
    assert _body(response) == {"result": "UNKNOWN"}
    entry = only_entry(
        caplog, log, event="shared_auth_compare_routes", stage="compare")
    assert entry["at"].endswith(":broken")


def test_compare_success_is_silent(caplog):
    log = shared_auth_compare_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = _compare(returns("MATCH"))
    assert response.status_code == 200
    assert _body(response) == {"result": "MATCH"}
    assert_silent(caplog, log)


# --- 8. mcp_oauth.token: authorization code consume -----------------------------------

class _OauthStore:
    def __init__(self, error=None):
        self.error = error

    async def consume_oauth_code(self, **kwargs):
        if self.error is not None:
            raise self.error
        return None


def _token(monkeypatch, store):
    form = {
        "grant_type": "authorization_code", "code": "synthetic-code",
        "redirect_uri": "https://client.example.test/callback",
        "code_verifier": "v" * 43,
    }
    client = {"client_id": "mcpc_" + "0" * 32, "client_name": "synthetic-client"}
    monkeypatch.setattr(mcp_oauth, "_read_form", returns(form))
    monkeypatch.setattr(mcp_oauth, "_client_auth", returns((client, None)))
    monkeypatch.setattr(mcp_oauth, "_store", returns_value(store))
    return asyncio.run(mcp_oauth.token(request_stub(method="POST")))


def test_token_consume_oauth_code_failure_logs(monkeypatch, caplog):
    log = mcp_oauth._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = _token(monkeypatch, _OauthStore(error=RuntimeError(BODY)))
    assert response.status_code == 503
    assert _body(response) == {"error": "temporarily_unavailable"}
    entry = only_entry(
        caplog, log, event="mcp_oauth", stage="token_consume_oauth_code")
    assert entry["at"].endswith(":consume_oauth_code")


def test_token_consume_oauth_code_success_is_silent(monkeypatch, caplog):
    log = mcp_oauth._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = _token(monkeypatch, _OauthStore())
    assert response.status_code == 400
    assert _body(response) == {"error": "invalid_grant"}
    assert_silent(caplog, log)


# --- 9. b66_admin_routes._admin -------------------------------------------------------

def _admin(monkeypatch, is_google_admin):
    monkeypatch.setattr(b66_admin_routes, "current_user_id", returns_value(USER))
    store = SimpleNamespace(is_google_admin=is_google_admin)
    request = request_stub(state=SimpleNamespace(b66_member_admin_store=store))
    return store, asyncio.run(b66_admin_routes._admin(request))


def test_admin_authority_failure_logs(monkeypatch, caplog):
    log = b66_admin_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        _, (store, uid, response) = _admin(monkeypatch, broken)
    assert (store, uid) == (None, None)
    assert response.status_code == 503
    assert _body(response) == {"ok": False, "error": {"code": "admin_unavailable"}}
    entry = only_entry(
        caplog, log, event="b66_admin_routes", stage="admin_is_google_admin")
    assert entry["at"].endswith(":broken")


def test_admin_authority_success_and_refusal_are_silent(monkeypatch, caplog):
    log = b66_admin_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        store, (found, uid, response) = _admin(monkeypatch, returns(True))
        assert (found, uid, response) == (store, USER, None)
        _, (found, uid, response) = _admin(monkeypatch, returns(False))
        assert (found, uid) == (None, None)
        assert response.status_code == 403
    assert_silent(caplog, log)


# --- 10. usage_gate.UsageGate.authorize_conversion ------------------------------------

class _FailingConversionStore(usage_gate.InMemoryUsageCounterStore):
    async def consume_conversion(self, **kwargs):
        raise RuntimeError(BODY)


def _authorize_conversion(store):
    settings = SimpleNamespace(
        runtime_mode="b14", quota_salt="synthetic-quota-salt-0123456789abcdef",
        conversion_daily_limits={"free": 2})
    gate = usage_gate.UsageGate(settings, store)
    return asyncio.run(gate.authorize_conversion(user_id=USER, grade="free"))


def test_authorize_conversion_failure_logs_and_stays_unavailable(caplog):
    log = usage_gate._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        decision = _authorize_conversion(_FailingConversionStore())
    assert decision.allowed is False
    assert decision.status_code == 503
    assert decision.code == "live_abuse_gate_unavailable"
    entry = only_entry(
        caplog, log, event="usage_gate", stage="authorize_conversion")
    assert entry["at"].endswith(":consume_conversion")


def test_authorize_conversion_success_is_silent(caplog):
    log = usage_gate._LOG.name
    store = usage_gate.InMemoryUsageCounterStore()
    with caplog.at_level(logging.WARNING, logger=log):
        decision = _authorize_conversion(store)
    assert decision.allowed is True
    assert decision.count == 1
    assert_silent(caplog, log)
