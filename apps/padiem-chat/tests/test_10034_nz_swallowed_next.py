"""#10034 n~z 다음 10곳: swallowed failures leave one bounded log line.

Each site keeps the same return value and behaviour. The failure tests prove
one warning line with kind and place only; the normal tests prove silence.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from types import SimpleNamespace

from starlette.requests import Request

from app import config
from app import external_token_revoke
from app import oracle_mesh_engine_auth
from app import oracle_mesh_shell_input
from app import pc_command_scope_recovery
from app import persona_key_routes
from app import saved_output_purge
from app import session_revocation_guard
from app import shared_auth_adapter
from app import shared_login_flow
from app import shared_session_revoke
from app import usage_gate

SECRET = "synthetic-exception-message-not-logged"
USER = "usr_" + "a" * 32
SUBJECT = "sub_synthetic_owner"


def _records(caplog, logger):
    name = logger if isinstance(logger, str) else logger.name
    return [record for record in caplog.records if record.name == name]


def _only_entry(caplog, logger, *, event, stage, exception):
    records = _records(caplog, logger)
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    message = records[0].getMessage()
    assert SECRET not in message
    entry = json.loads(message)
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert (entry["event"], entry["stage"], entry["exception"]) == (event, stage, exception)
    assert entry["at"]
    return entry


# --- 1. session_revocation_guard._resolve_local_verdict -------------------------------

class _VerdictCache:
    def __init__(self, error=None):
        self.error = error

    async def resolve_local_product_user(self, account_id):
        return USER

    async def is_revoked(self, **kwargs):
        if self.error is not None:
            raise self.error
        return False


def _verdict_scope():
    cookie = f"{session_revocation_guard.ACCESS_COOKIE}=synthetic-access"
    return {"type": "http", "headers": [(b"cookie", cookie.encode())]}


def _local_verdict(monkeypatch, cache):
    async def verified(*args, **kwargs):
        return {"accountId": SUBJECT, "sessionId": "SID_SYNTHETIC"}, "ok"

    monkeypatch.setattr(session_revocation_guard, "_verify_access_token_locally", verified)
    middleware = session_revocation_guard.SessionRevocationGuardMiddleware.__new__(
        session_revocation_guard.SessionRevocationGuardMiddleware)
    state = SimpleNamespace(auth_validation_cache=cache)
    return asyncio.run(middleware._resolve_local_verdict(_verdict_scope(), state, SimpleNamespace()))


def test_local_verdict_revocation_error_logs_and_stays_unavailable(monkeypatch, caplog):
    cache = _VerdictCache(error=RuntimeError(SECRET))
    with caplog.at_level(logging.WARNING, logger=session_revocation_guard._LOG.name):
        verdict = _local_verdict(monkeypatch, cache)
    assert verdict.authenticated is False
    assert verdict.reason == "unavailable"
    assert verdict.canonical_session_id == "SID_SYNTHETIC"
    _only_entry(caplog, session_revocation_guard._LOG,
                event="session_revocation_guard", stage="resolve_local_verdict",
                exception="RuntimeError")


def test_local_verdict_normal_is_silent(monkeypatch, caplog):
    cache = _VerdictCache()
    with caplog.at_level(logging.WARNING, logger=session_revocation_guard._LOG.name):
        verdict = _local_verdict(monkeypatch, cache)
    assert verdict.authenticated is True and verdict.reason == "active"
    assert _records(caplog, session_revocation_guard._LOG) == []


# --- 2. shared_session_revoke.flush_pending ------------------------------------------

class _RevokeStmt:
    def __init__(self, db, sql):
        self.db, self.sql = db, sql

    def bind(self, *args):
        return self

    async def first(self):
        return {"user_id": USER}

    async def run(self):
        if "UPDATE shared_session_revoke_pending" in self.sql:
            raise RuntimeError(SECRET)
        return None


class _RevokeDb:
    def prepare(self, sql):
        return _RevokeStmt(self, sql)


def _flush_revoke(monkeypatch, *, ok):
    async def attempt(request, user_id):
        return (ok, 1 if ok else 0, "ok" if ok else "http_error")

    monkeypatch.setattr(shared_session_revoke, "_attempt", attempt)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        account_data_db=_RevokeDb(), settings=SimpleNamespace())))
    return asyncio.run(shared_session_revoke.flush_pending(request, USER))


def test_flush_revoke_attempts_error_logs_and_still_returns_false(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=shared_session_revoke._LOG.name):
        assert _flush_revoke(monkeypatch, ok=False) is False
    _only_entry(caplog, shared_session_revoke._LOG,
                event="shared_session_revoke", stage="flush_pending_attempts",
                exception="RuntimeError")


def test_flush_revoke_normal_is_silent(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=shared_session_revoke._LOG.name):
        assert _flush_revoke(monkeypatch, ok=True) is True
    assert _records(caplog, shared_session_revoke._LOG) == []


# --- 3. shared_auth_adapter.invalidate_session ---------------------------------------

class _InvalidateCache:
    def __init__(self):
        self.invalidated = []
        self.invalidated_all = 0

    async def invalidate_session(self, *args):
        self.invalidated.append(args)

    async def invalidate_all(self):
        self.invalidated_all += 1


def _invalidate_session(verifier):
    auth = shared_auth_adapter.SharedChatAuth(
        verifier=verifier, authority=None, legacy=lambda request: None)
    cache = _InvalidateCache()
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        auth_validation_cache=cache)))
    asyncio.run(auth.invalidate_session(request, "synthetic-shared-token"))
    return cache


def test_shared_auth_invalidate_verify_error_logs_and_invalidates_all(caplog):
    class Verifier:
        async def verify(self, token):
            raise RuntimeError(SECRET)

    logger = shared_auth_adapter._LOG
    with caplog.at_level(logging.WARNING, logger=logger.name):
        cache = _invalidate_session(Verifier())
    assert cache.invalidated_all == 1 and cache.invalidated == []
    _only_entry(caplog, logger, event="shared_auth_adapter",
                stage="invalidate_session_verify", exception="RuntimeError")


def test_shared_auth_invalidate_normal_is_silent(caplog):
    class Verifier:
        async def verify(self, token):
            return {"accountId": SUBJECT, "sessionId": "SID_SYNTHETIC"}

    logger = shared_auth_adapter._LOG
    with caplog.at_level(logging.WARNING, logger=logger.name):
        cache = _invalidate_session(Verifier())
    assert cache.invalidated == [("shared", SUBJECT, "SID_SYNTHETIC")]
    assert cache.invalidated_all == 0
    assert _records(caplog, logger) == []


# --- 4. shared_login_flow.refresh record_allowed_session ----------------------------

class _LoginCache:
    def __init__(self, error=None):
        self.error = error
        self.calls = []

    async def record_allowed_session(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error


class _Crypto:
    async def sign(self, key, data):
        return b"x" * 64


def _refresh_flow(monkeypatch, cache):
    async def exchange(url, data):
        return {"access_token": "synthetic-access", "refresh_token": "synthetic-refresh"}

    async def resolve(request, access):
        return USER

    async def issue_session(request, user, access, refresh):
        raise AssertionError("refresh must not issue a login session")

    async def verify(token):
        return {"sessionId": "SID_SYNTHETIC"}

    async def pending(request, user_id):
        return False

    async def flushed(request, user_id):
        return True

    monkeypatch.setattr(config, "session_local_verify_enabled", lambda settings: True)
    monkeypatch.setattr(shared_session_revoke, "has_pending", pending)
    monkeypatch.setattr(shared_session_revoke, "flush_pending", flushed)
    monkeypatch.setattr(external_token_revoke, "flush_pending", flushed)
    flow = shared_login_flow.SharedLoginFlow(
        state_key=b"k" * 32, client_id="b62", kid="synthetic",
        client_jwk={"kty": "EC", "crv": "P-256", "x": "x", "y": "y", "d": "d"},
        operator_guard=lambda request: True, legacy_user=lambda request: None,
        comparator=lambda *args: None, exchange=exchange, crypto=_Crypto(),
        resolve_account=resolve, issue_session=issue_session, clock=lambda: 1000,
    )
    flow.auth = SimpleNamespace(verifier=SimpleNamespace(verify=verify))
    scope = {
        "type": "http", "method": "POST", "path": "/auth/shared/refresh",
        "query_string": b"",
        "headers": [
            (b"cookie", (shared_login_flow.REFRESH_COOKIE + "=synthetic-refresh").encode()),
            (b"origin", b"https://chat.padiem.net"),
        ],
        "app": SimpleNamespace(state=SimpleNamespace(auth_validation_cache=cache)),
    }
    return asyncio.run(flow.refresh(Request(scope)))


def test_refresh_cache_record_error_logs_and_keeps_200(monkeypatch, caplog):
    cache = _LoginCache(error=RuntimeError(SECRET))
    logger = shared_login_flow.logger
    with caplog.at_level(logging.WARNING, logger=logger.name):
        response = _refresh_flow(monkeypatch, cache)
    assert response.status_code == 200
    assert response.headers.getlist("set-cookie")
    assert len(cache.calls) == 1
    _only_entry(caplog, logger, event="shared_login_flow",
                stage="refresh_record_allowed_session", exception="RuntimeError")


def test_refresh_cache_record_normal_is_silent(monkeypatch, caplog):
    cache = _LoginCache()
    logger = shared_login_flow.logger
    with caplog.at_level(logging.WARNING, logger=logger.name):
        response = _refresh_flow(monkeypatch, cache)
    assert response.status_code == 200 and len(cache.calls) == 1
    assert _records(caplog, logger) == []


# --- 5. usage_gate refund_acquired ---------------------------------------------------

class _UsageStmt:
    def __init__(self, db, sql):
        self.db, self.sql = db, sql

    def bind(self, *args):
        return self

    async def run(self):
        self.db.runs.append(self.sql)
        if self.db.fail_refund and self.sql.startswith("UPDATE live_usage_buckets"):
            raise RuntimeError(SECRET)
        return None


class _UsageDb:
    def __init__(self, fail_refund):
        self.fail_refund = fail_refund
        self.runs = []

    def prepare(self, sql):
        return _UsageStmt(self, sql)

    async def batch(self, statements):
        return [
            SimpleNamespace(results=[{"request_count": 1}], meta={"changes": 1}),
            SimpleNamespace(results=[], meta={"changes": 0}),
            SimpleNamespace(results=[], meta={"changes": 0}),
        ]


def _consume_usage(fail_refund):
    store = usage_gate.D1UsageCounterStore(_UsageDb(fail_refund))
    return asyncio.run(store.consume(
        subject_type="user", subject_key=USER,
        minute_bucket="2026-12-18T00:00:00Z", day_bucket="2026-12-18T00:00:00Z",
        burst_limit=5, daily_limit=5, global_daily_limit=5,
        updated_at="2026-12-18T00:00:00Z",
    ))


def test_usage_refund_error_logs_and_keeps_same_decision(caplog):
    with caplog.at_level(logging.WARNING, logger=usage_gate._LOG.name):
        decision = _consume_usage(True)
    assert decision.allowed is False and decision.code == "quota_exhausted"
    _only_entry(caplog, usage_gate._LOG, event="usage_gate",
                stage="refund_acquired", exception="RuntimeError")


def test_usage_refund_normal_is_silent(caplog):
    with caplog.at_level(logging.WARNING, logger=usage_gate._LOG.name):
        decision = _consume_usage(False)
    assert decision.allowed is False and decision.code == "quota_exhausted"
    assert _records(caplog, usage_gate._LOG) == []


# --- 6. oracle_mesh_engine_auth._engine_pc_files_owner -------------------------------


class _Identity:
    def __init__(self, fail):
        self.fail = fail

    async def resolve_product_user_for_subject(self, **kwargs):
        if self.fail:
            raise RuntimeError(SECRET)
        return USER

    async def resolve_current_auth_session(self, **kwargs):
        session = SimpleNamespace(
            product_id="b62", tenant_id="tenant-synthetic", session_id="SID_SYNTHETIC",
            subject=SimpleNamespace(subject_id=SUBJECT), is_active=lambda now: True,
        )
        return session


def _engine_owner(monkeypatch, fail):
    from padiem_control_plane import b54_identity_bridge

    async def bridged(identity, user_id):
        return SimpleNamespace(auth_session=SimpleNamespace(
            subject=SimpleNamespace(subject_id=SUBJECT), tenant_id="tenant-synthetic",
        ))

    monkeypatch.setattr(b54_identity_bridge, "resolve_current_b54_canonical_session", bridged)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        control_plane_identity_authority=_Identity(fail))))
    return asyncio.run(oracle_mesh_engine_auth._engine_pc_files_owner(
        request, product="chat", subject_id=SUBJECT))


def test_engine_owner_error_logs_and_keeps_401(monkeypatch, caplog):
    logger = oracle_mesh_engine_auth._LOG
    with caplog.at_level(logging.WARNING, logger=logger.name):
        uid, session, response = _engine_owner(monkeypatch, True)
    assert uid is None and session is None and response.status_code == 401
    _only_entry(caplog, logger, event="oracle_mesh_engine_auth",
                stage="engine_pc_files_owner_resolve_user", exception="RuntimeError")


def test_engine_owner_normal_is_silent(monkeypatch, caplog):
    logger = oracle_mesh_engine_auth._LOG
    with caplog.at_level(logging.WARNING, logger=logger.name):
        uid, session, response = _engine_owner(monkeypatch, False)
    assert uid == USER and response is None and session.tenant_id == "tenant-synthetic"
    assert _records(caplog, logger) == []


# --- 7. pc_command_scope_recovery.active_owner_link ----------------------------------


def _active_link(error):
    async def reader(**kwargs):
        if error is not None:
            raise error
        return []

    store = SimpleNamespace(list_helper_update_preferences=reader)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        pc_device_pairing_store=store)))
    return asyncio.run(pc_command_scope_recovery.active_owner_link(
        request, owner_id=USER, device_id=None))


def test_active_owner_link_error_logs_and_returns_unavailable(caplog):
    logger = pc_command_scope_recovery._LOG
    with caplog.at_level(logging.WARNING, logger=logger.name):
        result = _active_link(RuntimeError(SECRET))
    assert result == "unavailable"
    _only_entry(caplog, logger, event="pc_command_scope_recovery",
                stage="active_owner_link", exception="RuntimeError")


def test_active_owner_link_normal_is_silent(caplog):
    logger = pc_command_scope_recovery._LOG
    with caplog.at_level(logging.WARNING, logger=logger.name):
        result = _active_link(None)
    assert result == "empty"
    assert _records(caplog, logger) == []


# --- 8. oracle_mesh_shell_input.discard_shell_input ----------------------------------


def _discard_input(error):
    async def call(*args, **kwargs):
        if error is not None:
            raise error
        return True

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        queue_client=SimpleNamespace(call=call))))
    ref = oracle_mesh_shell_input.ShellInput(
        "a" * 32, "scope-synthetic", "b" * 64, "bash")
    asyncio.run(oracle_mesh_shell_input.discard_shell_input(request, ref))


def test_discard_shell_input_error_logs_and_returns_none(caplog):
    logger = oracle_mesh_shell_input._LOG
    with caplog.at_level(logging.WARNING, logger=logger.name):
        assert _discard_input(RuntimeError(SECRET)) is None
    _only_entry(caplog, logger, event="oracle_mesh_shell_input",
                stage="discard_shell_input", exception="RuntimeError")


def test_discard_shell_input_normal_is_silent(caplog):
    logger = oracle_mesh_shell_input._LOG
    with caplog.at_level(logging.WARNING, logger=logger.name):
        assert _discard_input(None) is None
    assert _records(caplog, logger) == []


# --- 9. saved_output_purge.purge_expired_saved_outputs -------------------------------


class _PurgeStmt:
    def __init__(self, db, sql):
        self.db, self.sql = db, sql

    def bind(self, *args):
        return self

    async def run(self):
        if self.sql.startswith("SELECT"):
            return SimpleNamespace(results=[{
                "id": "out_synthetic", "user_id": USER,
                "deleted_at": "2020-01-01T00:00:00Z", "purging_at": None,
            }])
        if self.sql.startswith("UPDATE saved_outputs SET purging_at=?"):
            return SimpleNamespace(meta={"changes": 1})
        if self.sql.startswith("DELETE"):
            if self.db.fail_cleanup:
                raise RuntimeError(SECRET)
            return SimpleNamespace(meta={"changes": 1})
        if "SET purging_at=NULL" in self.sql and self.db.fail_cleanup:
            raise RuntimeError(SECRET)
        return SimpleNamespace(meta={"changes": 1})


class _PurgeBinding:
    def __init__(self, fail_cleanup):
        self.fail_cleanup = fail_cleanup

    def prepare(self, sql):
        return _PurgeStmt(self, sql)


def _purge(fail_cleanup):
    now = datetime(2026, 12, 18, tzinfo=timezone.utc)
    return asyncio.run(saved_output_purge.purge_expired_saved_outputs(
        _PurgeBinding(fail_cleanup), now=now))


def test_saved_output_purge_cleanup_error_logs_and_keeps_failed_count(caplog):
    logger = saved_output_purge._LOG
    with caplog.at_level(logging.WARNING, logger=logger.name):
        result = _purge(True)
    assert result == {"outputs": 0, "failed_keys": 1}
    _only_entry(caplog, logger, event="saved_output_purge",
                stage="release_purging_claim", exception="RuntimeError")


def test_saved_output_purge_normal_is_silent(caplog):
    logger = saved_output_purge._LOG
    with caplog.at_level(logging.WARNING, logger=logger.name):
        result = _purge(False)
    assert result == {"outputs": 1, "failed_keys": 0}
    assert _records(caplog, logger) == []


# --- 10. persona_key_routes.admin_persona_keys_issue ---------------------------------


class _KeyStore:
    async def is_canonical_google_account(self, account_id):
        return True


def _issue_key(monkeypatch, fail):
    async def central_admin(request):
        return None

    async def body(request):
        return {"account_id": SUBJECT, "label": "synthetic-label"}

    async def issue(store, audit, **kwargs):
        if fail:
            raise RuntimeError(SECRET)
        return {"id": "pk_synthetic", "account_id": SUBJECT}, "synthetic-issued-value"

    monkeypatch.setattr(persona_key_routes, "_central_admin", central_admin)
    monkeypatch.setattr(persona_key_routes, "_json_body", body)
    monkeypatch.setattr(persona_key_routes, "current_user_id", lambda request: USER)
    monkeypatch.setattr(persona_key_routes, "issue_persona_key", issue)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        persona_key_store=_KeyStore(), ops_audit_store=None,
        central_model_admin_authorizer=None)))
    return asyncio.run(persona_key_routes.admin_persona_keys_issue(request))


def test_admin_key_issue_error_logs_and_keeps_503(monkeypatch, caplog):
    logger = persona_key_routes.log
    with caplog.at_level(logging.WARNING, logger=logger.name):
        response = _issue_key(monkeypatch, True)
    assert response.status_code == 503
    assert json.loads(response.body)["error"]["code"] == "persona_key_unavailable"
    _only_entry(caplog, logger, event="persona_key_routes",
                stage="admin_persona_keys_issue", exception="RuntimeError")


def test_admin_key_issue_normal_is_silent(monkeypatch, caplog):
    logger = persona_key_routes.log
    with caplog.at_level(logging.WARNING, logger=logger.name):
        response = _issue_key(monkeypatch, False)
    assert response.status_code == 200
    assert json.loads(response.body)["ok"] is True
    assert _records(caplog, logger) == []
