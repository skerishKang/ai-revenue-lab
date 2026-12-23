"""#10034 chat remaining batch 7: 10 swallowed failures log kind and place only."""
from __future__ import annotations

import base64
import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app import account_deletion
from app import android_auth_routes
from app import android_device_enrollment_routes
from app import android_device_phone_enrollment_routes
from app import auth_routes
from app import b54_canonical_session
from app import calendar_session_authority
from app import password_rpc
from app import pc_device_pairing_routes
from app import padiem_pc_account_device_service
from app import session_revocation_guard
from app import usage_gate

from padiem_control_plane.auth_sessions import AuthSessionSnapshot, AuthSessionState
from padiem_control_plane.contracts import CanonicalSubjectRef, SubjectType
from padiem_control_plane.padiem_connector_enrollment import ConnectorEnrollmentScope
from padiem_control_plane.tenants import TenantMembershipRole

BODY = "synthetic-private-failure-marker"


def _records(caplog, logger_name):
    return [record for record in caplog.records if record.name == logger_name]


def _only_entry(caplog, logger_name, *, event, stage, exception="RuntimeError"):
    records = _records(caplog, logger_name)
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    message = records[0].getMessage()
    assert BODY not in message
    entry = json.loads(message)
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert (entry["event"], entry["stage"], entry["exception"]) == (event, stage, exception)
    return entry


async def _broken(*args, **kwargs):
    raise RuntimeError(BODY)


async def _broken_sync(*args, **kwargs):
    raise RuntimeError(BODY)


# --- android_auth_routes._authorized_record ------------------------------------------

_HANDOFF_ID = "aho_" + "a" * 24
_CLAIM_SECRET = "synthetic-claim-secret-value"


def _android_request(store, *, secret="s" * 32):
    settings = SimpleNamespace(session_secret=secret)
    state = SimpleNamespace(settings=settings, android_handoff_store=store)
    return SimpleNamespace(
        app=SimpleNamespace(state=state),
        path_params={"handoff_id": _HANDOFF_ID},
        headers={android_auth_routes.ANDROID_HANDOFF_SECRET_HEADER: _CLAIM_SECRET},
    )


async def test_android_authorized_record_store_failure_logs(caplog):
    store = SimpleNamespace(get=_broken)
    with caplog.at_level(logging.WARNING, logger=android_auth_routes._LOG.name):
        record, error = await android_auth_routes._authorized_record(_android_request(store))
    assert record is None
    assert error.status_code == 503
    assert json.loads(error.body)["error"]["code"] == "android_handoff_unavailable"
    entry = _only_entry(
        caplog, android_auth_routes._LOG.name,
        event="android_auth_routes", stage="authorized_record")
    assert entry["at"].endswith(":_broken")


async def test_android_authorized_record_success_is_silent(caplog):
    secret_hash = android_auth_routes._hash_claim_secret(
        SimpleNamespace(session_secret="s" * 32), _CLAIM_SECRET)

    async def get(handoff_id):
        assert handoff_id == _HANDOFF_ID
        return SimpleNamespace(secret_hash=secret_hash)

    with caplog.at_level(logging.WARNING, logger=android_auth_routes._LOG.name):
        record, error = await android_auth_routes._authorized_record(
            _android_request(SimpleNamespace(get=get)))
    assert record is not None and error is None
    assert _records(caplog, android_auth_routes._LOG.name) == []


# --- password_rpc._verify_credentials ------------------------------------------------

def _credential():
    return SimpleNamespace(
        user=SimpleNamespace(id="usr_1"), password_hash="synthetic-hash",
        locked_until=None, failed_attempts=0,
    )


async def _password_ok(*args, **kwargs):
    return True


async def test_password_rpc_reset_failure_logs_and_refuses(monkeypatch, caplog):
    store = SimpleNamespace(
        find_password_credential=_quiet_value(_credential()),
        reset_password_failures=_broken,
    )
    monkeypatch.setattr(password_rpc, "verify_password_async", _password_ok)
    payload = {"email": "user@example.com", "password": "synthetic-pass-1"}
    with caplog.at_level(logging.WARNING, logger=password_rpc._LOG.name):
        response = await password_rpc._verify_credentials(None, store, payload)
    assert response.status_code == 503
    assert json.loads(response.body)["error"]["code"] == "auth_storage_error"
    entry = _only_entry(
        caplog, password_rpc._LOG.name,
        event="password_rpc", stage="reset_password_failures")
    assert entry["at"].endswith(":_broken")


async def test_password_rpc_reset_success_is_silent(monkeypatch, caplog):
    async def reset(user_id):
        assert user_id == "usr_1"

    store = SimpleNamespace(
        find_password_credential=_quiet_value(_credential()),
        reset_password_failures=reset,
    )
    monkeypatch.setattr(password_rpc, "verify_password_async", _password_ok)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    payload = {"email": "user@example.com", "password": "synthetic-pass-1"}
    with caplog.at_level(logging.WARNING, logger=password_rpc._LOG.name):
        response = await password_rpc._verify_credentials(request, store, payload)
    assert response.status_code == 200
    assert json.loads(response.body)["ok"] is True
    assert _records(caplog, password_rpc._LOG.name) == []


def _quiet_value(value):
    async def call(*args, **kwargs):
        return value

    return call


# --- calendar_session_authority.resolve_calendar_session -----------------------------

def _calendar_request():
    history = SimpleNamespace(get_user=_quiet_value({"id": "usr_1"}))
    state = SimpleNamespace(
        history_store=history,
        identity_shadow_store=object(),
        control_plane_identity_authority=object(),
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


def _patch_calendar_auth(monkeypatch):
    monkeypatch.setattr(calendar_session_authority, "auth_ready", lambda request: True)
    monkeypatch.setattr(
        calendar_session_authority, "current_user_id", lambda request: "usr_1")
    monkeypatch.setattr(
        calendar_session_authority, "request_canonical_session_id", lambda request: "sid_1")


async def test_calendar_session_authority_failure_logs_unavailable(monkeypatch, caplog):
    _patch_calendar_auth(monkeypatch)
    monkeypatch.setattr(
        calendar_session_authority, "resolve_refreshed_session", _broken)
    with caplog.at_level(logging.WARNING, logger=calendar_session_authority._LOG.name):
        verdict = await calendar_session_authority.resolve_calendar_session(
            _calendar_request(), path=calendar_session_authority.CALENDAR_PATH_STATUS)
    assert verdict.reason == calendar_session_authority.CALENDAR_SESSION_UNAVAILABLE
    entry = _only_entry(
        caplog, calendar_session_authority._LOG.name,
        event="calendar_session_authority", stage="resolve_authority")
    assert entry["at"].endswith(":_broken")


async def test_calendar_session_authority_success_is_silent(monkeypatch, caplog):
    _patch_calendar_auth(monkeypatch)

    async def resolve(**kwargs):
        return SimpleNamespace(
            session_id="sid_1", product_id="b54-padiem-claw",
            subject=SimpleNamespace(subject_id="sub_1"),
        )

    monkeypatch.setattr(
        calendar_session_authority, "resolve_refreshed_session", resolve)
    with caplog.at_level(logging.WARNING, logger=calendar_session_authority._LOG.name):
        verdict = await calendar_session_authority.resolve_calendar_session(
            _calendar_request(), path=calendar_session_authority.CALENDAR_PATH_STATUS)
    assert verdict.resolved is True
    assert _records(caplog, calendar_session_authority._LOG.name) == []


# --- session_revocation_guard._verify_access_token_locally ---------------------------

def _token_with_kid(kid):
    header = base64.urlsafe_b64encode(
        json.dumps({"alg": "ES256", "kid": kid}).encode("utf-8")
    ).rstrip(b"=").decode("ascii")
    return header + ".synthetic-payload.synthetic-signature"


def _cached_verifier(verify_fn):
    return SimpleNamespace(
        cached=[{"kid": "kid1"}], until=100, clock=lambda: 50,
        _keys=lambda refresh: None, verify=verify_fn,
        last_refresh_reason="jwks_refreshed",
    )


def _patch_cached_verify(monkeypatch, verify_fn):
    monkeypatch.setattr(
        session_revocation_guard, "load_padiem_auth_verify_module",
        lambda: SimpleNamespace(_fetch=None))
    monkeypatch.setattr(
        session_revocation_guard, "get_local_token_verifier",
        lambda state: _cached_verifier(verify_fn))


async def test_session_guard_cached_verify_failure_logs_unavailable(monkeypatch, caplog):
    _patch_cached_verify(monkeypatch, _broken_sync)
    with caplog.at_level(logging.WARNING, logger=session_revocation_guard._LOG.name):
        result = await session_revocation_guard._verify_access_token_locally(
            None, _token_with_kid("kid1"))
    assert result == (None, "unavailable")
    entry = _only_entry(
        caplog, session_revocation_guard._LOG.name,
        event="session_revocation_guard",
        stage="verify_access_token_locally_verify_cached")
    assert entry["at"].endswith(":_broken_sync")


async def test_session_guard_cached_verify_success_is_silent(monkeypatch, caplog):
    _patch_cached_verify(monkeypatch, lambda raw: {"sub": "usr_1"})
    with caplog.at_level(logging.WARNING, logger=session_revocation_guard._LOG.name):
        result = await session_revocation_guard._verify_access_token_locally(
            None, _token_with_kid("kid1"))
    assert result == ({"sub": "usr_1"}, "ok")
    assert _records(caplog, session_revocation_guard._LOG.name) == []


# --- android_device_enrollment_routes.android_enrollment_challenge -------------------

def _enrollment_request():
    state = SimpleNamespace(
        connector_enrollment_async_host=SimpleNamespace(issue=lambda **kwargs: None),
        control_plane_identity_authority=SimpleNamespace(
            grant_connector_enrollment_consent=lambda **kwargs: None),
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


def _patch_enrollment_auth(monkeypatch):
    monkeypatch.setattr(auth_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(auth_routes, "current_user_id", lambda request: "usr_1")


async def test_android_enrollment_challenge_failure_logs(monkeypatch, caplog):
    _patch_enrollment_auth(monkeypatch)
    monkeypatch.setattr(
        b54_canonical_session, "resolve_current_b54_canonical_session", _broken)
    with caplog.at_level(
            logging.WARNING, logger=android_device_enrollment_routes._LOG.name):
        response = await android_device_enrollment_routes.android_enrollment_challenge(
            _enrollment_request())
    assert response.status_code == 503
    assert json.loads(response.body)["error"]["code"] == (
        "enrollment_server_dependency_unavailable")
    entry = _only_entry(
        caplog, android_device_enrollment_routes._LOG.name,
        event="android_device_enrollment_routes",
        stage="android_enrollment_challenge")
    assert entry["at"].endswith(":_broken")


async def test_android_enrollment_challenge_refusal_is_silent(monkeypatch, caplog):
    _patch_enrollment_auth(monkeypatch)
    monkeypatch.setattr(
        b54_canonical_session, "resolve_current_b54_canonical_session",
        _quiet_value(None))
    with caplog.at_level(
            logging.WARNING, logger=android_device_enrollment_routes._LOG.name):
        response = await android_device_enrollment_routes.android_enrollment_challenge(
            _enrollment_request())
    assert response.status_code == 401
    assert json.loads(response.body)["error"]["code"] == "canonical_session_required"
    assert _records(caplog, android_device_enrollment_routes._LOG.name) == []


# --- android_device_phone_enrollment_routes.android_enrollment_redeem ---------------

_PHONE_FIELDS = {
    "challenge_id": "challenge.synthetic.1",
    "device_id": "device.android.1",
    "proof_ref": "pairing-proof:" + "a" * 64,
}


def _patch_phone_route(monkeypatch, port):
    monkeypatch.setattr(
        android_device_phone_enrollment_routes, "_phone_completion",
        lambda request: port)
    monkeypatch.setattr(
        android_device_phone_enrollment_routes, "_payload",
        _quiet_value(dict(_PHONE_FIELDS)))


async def test_android_phone_redeem_failure_logs(monkeypatch, caplog):
    _patch_phone_route(monkeypatch, SimpleNamespace(redeem=_broken))
    with caplog.at_level(
            logging.WARNING, logger=android_device_phone_enrollment_routes._LOG.name):
        response = await android_device_phone_enrollment_routes.android_enrollment_redeem(
            SimpleNamespace())
    assert response.status_code == 503
    assert json.loads(response.body)["error"]["code"] == (
        "enrollment_server_dependency_unavailable")
    entry = _only_entry(
        caplog, android_device_phone_enrollment_routes._LOG.name,
        event="android_device_phone_enrollment_routes",
        stage="android_enrollment_redeem")
    assert entry["at"].endswith(":_broken")


async def test_android_phone_redeem_success_is_silent(monkeypatch, caplog):
    async def redeem(**kwargs):
        return {"receipt": "synthetic"}, b"synthetic-credential"

    _patch_phone_route(monkeypatch, SimpleNamespace(redeem=redeem))
    monkeypatch.setattr(
        android_device_phone_enrollment_routes, "public_redeem_receipt",
        lambda receipt, expected_device_id: {"receipt": "synthetic"})
    with caplog.at_level(
            logging.WARNING, logger=android_device_phone_enrollment_routes._LOG.name):
        response = await android_device_phone_enrollment_routes.android_enrollment_redeem(
            SimpleNamespace())
    assert response.status_code == 200
    assert _records(caplog, android_device_phone_enrollment_routes._LOG.name) == []


# --- pc_device_pairing_routes._await_store -------------------------------------------

async def test_pc_pairing_await_store_failure_logs(caplog):
    with caplog.at_level(logging.WARNING, logger=pc_device_pairing_routes._LOG.name):
        value, refused = await pc_device_pairing_routes._await_store(_broken, code="x")
    assert value is None
    assert refused.status_code == 503
    assert json.loads(refused.body)["error"]["code"] == "pc_pairing_unavailable"
    entry = _only_entry(
        caplog, pc_device_pairing_routes._LOG.name,
        event="pc_device_pairing_routes", stage="await_store")
    assert entry["at"].endswith(":_broken")


async def test_pc_pairing_await_store_success_is_silent(caplog):
    async def action(**values):
        return {"ok": True}

    with caplog.at_level(logging.WARNING, logger=pc_device_pairing_routes._LOG.name):
        value, refused = await pc_device_pairing_routes._await_store(action, code="x")
    assert value == {"ok": True} and refused is None
    assert _records(caplog, pc_device_pairing_routes._LOG.name) == []


# --- padiem_pc_account_device_service._trusted_directory -----------------------------

def _pc_owner():
    now = datetime.now(timezone.utc)
    return padiem_pc_account_device_service.VerifiedPcOwnerContext(
        session=AuthSessionSnapshot(
            session_id="session.owner",
            product_id="b54-padiem-claw",
            subject=CanonicalSubjectRef(
                subject_type=SubjectType.USER, subject_id="subject.owner"),
            tenant_id="tenant.owner",
            issued_at=now - timedelta(minutes=5),
            expires_at=now + timedelta(days=30),
            state=AuthSessionState.ACTIVE,
        ),
        membership_role=TenantMembershipRole.OWNER,
        scope=ConnectorEnrollmentScope(
            owner_subject_id="subject.owner",
            account_ref="account.owner",
            workspace_ref="workspace.owner",
        ),
    )


def _pc_service(identity, broker):
    return padiem_pc_account_device_service.PadiemPcAccountDeviceService(
        identity=identity, broker=broker, read_enabled=True)


async def test_pc_account_device_directory_failure_logs(caplog):
    service = _pc_service(SimpleNamespace(resolve_current_owner_context=_broken),
                          SimpleNamespace())
    with caplog.at_level(
            logging.WARNING,
            logger=padiem_pc_account_device_service._LOG.name):
        result = await service._trusted_directory("session.owner")
    assert result is None
    entry = _only_entry(
        caplog, padiem_pc_account_device_service._LOG.name,
        event="padiem_pc_account_device_service", stage="trusted_directory")
    assert entry["at"].endswith(":_broken")


async def test_pc_account_device_directory_success_is_silent(caplog):
    identity = SimpleNamespace(
        resolve_current_owner_context=_quiet_value(_pc_owner()))
    broker = SimpleNamespace(device_directory=_quiet_value({"ok": True}))
    service = _pc_service(identity, broker)
    with caplog.at_level(
            logging.WARNING,
            logger=padiem_pc_account_device_service._LOG.name):
        result = await service._trusted_directory("session.owner")
    assert result is not None
    assert result[1] == {"ok": True}
    assert _records(caplog, padiem_pc_account_device_service._LOG.name) == []


# --- usage_gate.UsageGate.authorize --------------------------------------------------

def _usage_gate(store):
    settings = SimpleNamespace(
        runtime_mode="b14", quota_salt="synthetic-quota-salt",
        user_burst_limit=10, user_daily_limit=100, global_daily_limit=1000,
    )
    clock = lambda: datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    return usage_gate.UsageGate(settings, store, clock=clock)


async def test_usage_gate_authorize_store_failure_logs(caplog):
    gate = _usage_gate(SimpleNamespace(consume=_broken))
    with caplog.at_level(logging.WARNING, logger=usage_gate._LOG.name):
        decision = await gate.authorize(raw_ip=None, user_id="usr_1")
    assert decision.allowed is False
    assert decision.status_code == 503
    assert decision.code == "live_abuse_gate_unavailable"
    entry = _only_entry(
        caplog, usage_gate._LOG.name,
        event="usage_gate", stage="authorize_abuse_gate")
    assert entry["at"].endswith(":_broken")


async def test_usage_gate_authorize_success_is_silent(caplog):
    async def consume(**kwargs):
        return usage_gate.UsageDecision(allowed=True, subject_type="user")

    gate = _usage_gate(SimpleNamespace(consume=consume))
    with caplog.at_level(logging.WARNING, logger=usage_gate._LOG.name):
        decision = await gate.authorize(raw_ip=None, user_id="usr_1")
    assert decision.allowed is True
    assert _records(caplog, usage_gate._LOG.name) == []


# --- account_deletion._drain_cleanup -------------------------------------------------

_CLEANUP_TARGETS = [("r2_key", "synthetic/key"), ("r2_prefix", "synthetic/prefix/")]


async def test_account_deletion_drain_cleanup_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(account_deletion, "drain_account_cleanup", _broken)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    with caplog.at_level(logging.WARNING, logger=account_deletion._LOG.name):
        result = await account_deletion._drain_cleanup(request, None, _CLEANUP_TARGETS)
    assert result == {"done": 0, "failed": 0, "waiting": 0, "pending": 2}
    entry = _only_entry(
        caplog, account_deletion._LOG.name,
        event="account_deletion", stage="drain_cleanup")
    assert entry["at"].endswith(":_broken")


async def test_account_deletion_drain_cleanup_success_is_silent(monkeypatch, caplog):
    async def drain(db, ports, **kwargs):
        return {"done": 2, "failed": 0, "waiting": 0, "pending": 0}

    monkeypatch.setattr(account_deletion, "drain_account_cleanup", drain)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    with caplog.at_level(logging.WARNING, logger=account_deletion._LOG.name):
        result = await account_deletion._drain_cleanup(request, None, _CLEANUP_TARGETS)
    assert result == {"done": 2, "failed": 0, "waiting": 0, "pending": 0}
    assert _records(caplog, account_deletion._LOG.name) == []
