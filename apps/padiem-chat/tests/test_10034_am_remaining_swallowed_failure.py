"""#10034 a~m remaining 10 sites: log swallowed failures without changing results."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from padiem_control_plane.auth_sessions import AuthSessionSnapshot, AuthSessionState
from padiem_control_plane.contracts import CanonicalSubjectRef, SubjectType
from padiem_control_plane.local_agent_pc_access import (
    PcAccessOperation, ProductPcAccessGrant, ProductPcAccessPolicy,
)

from app import app_factory_health_static
from app import auth_routes
from app import b66_grade_models
from app import b66_pc_directory_routes
from app import b66_saved_skill_candidate_authority as candidate_authority
from app import canonical_connector_gateway_handoff as handoff
from app import connector_gateway_first_pairing_tls_review as first_pairing
from app import connector_gateway_tls_ingress_source_review as tls_ingress
from app import connector_native_pc_gateway_port as native_gateway
from app import connector_owner_setup_page as owner_setup
from app import history_store_core

USER = "usr_" + "a" * 32
OWNER = "usr_" + "b" * 32
WORKSPACE = "owner:" + OWNER
CHALLENGE = "pairing." + "c" * 32
DEVICE = "device.1"
LEASE = "gateway." + "d" * 32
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


# --- b66_pc_directory_routes: membership lookup failure ------------------------------

def _b66_policy():
    return ProductPcAccessPolicy(grants=(
        ProductPcAccessGrant(
            product_id="b66",
            operations=frozenset({PcAccessOperation.DEVICE_LIST}),
            workspace_ref=WORKSPACE,
        ),
    ))


async def test_b66_directory_membership_failure_logs_and_denies(caplog):
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        b66_pc_access_policy=_b66_policy(),
        b66_membership_enforced=True,
        b66_member_admin_store=SimpleNamespace(runtime_access=_broken),
    )))
    with caplog.at_level(logging.WARNING, logger=b66_pc_directory_routes._LOG.name):
        result = await b66_pc_directory_routes.b66_pc_operations_allowed(
            request, OWNER, WORKSPACE, (PcAccessOperation.DEVICE_LIST,))
    assert result is False
    entry = _only_entry(
        caplog, b66_pc_directory_routes._LOG.name,
        event="b66_pc_directory_routes", stage="b66_pc_operations_allowed")
    assert entry["at"].endswith(":_broken")


async def test_b66_directory_membership_success_stays_silent(caplog):
    async def runtime_access(user_id):
        assert user_id == OWNER
        return {"status": "approved"}

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        b66_pc_access_policy=_b66_policy(),
        b66_membership_enforced=True,
        b66_member_admin_store=SimpleNamespace(runtime_access=runtime_access),
    )))
    with caplog.at_level(logging.WARNING, logger=b66_pc_directory_routes._LOG.name):
        result = await b66_pc_directory_routes.b66_pc_operations_allowed(
            request, OWNER, WORKSPACE, (PcAccessOperation.DEVICE_LIST,))
    assert result is True
    assert _records(caplog, b66_pc_directory_routes._LOG.name) == []


# --- b66_grade_models: admin verification failure -----------------------------------

async def test_b66_verified_admin_failure_logs_and_returns_false(caplog):
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        b66_member_admin_store=SimpleNamespace(is_google_admin=_broken))))
    with caplog.at_level(logging.WARNING, logger=b66_grade_models._LOG.name):
        result = await b66_grade_models.b66_verified_admin(request, USER)
    assert result is False
    entry = _only_entry(
        caplog, b66_grade_models._LOG.name,
        event="b66_grade_models", stage="b66_verified_admin")
    assert entry["at"].endswith(":_broken")


async def test_b66_verified_admin_success_stays_silent(caplog):
    async def is_google_admin(user_id):
        return user_id == USER

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        b66_member_admin_store=SimpleNamespace(is_google_admin=is_google_admin))))
    with caplog.at_level(logging.WARNING, logger=b66_grade_models._LOG.name):
        result = await b66_grade_models.b66_verified_admin(request, USER)
    assert result is True
    assert _records(caplog, b66_grade_models._LOG.name) == []


# --- b66_saved_skill_candidate_authority: admin subject lookup -----------------------

def _candidate_authority(broken=False):
    async def admin_check(user_id):
        if broken:
            raise RuntimeError(BODY)
        return True

    authority = object.__new__(candidate_authority.D1B66SavedQuoteSkillCandidateOperatorAuthority)
    authority._member_admin_store = SimpleNamespace(is_google_admin=admin_check)
    return authority


async def test_candidate_authority_admin_failure_logs_and_returns_none(monkeypatch, caplog):
    monkeypatch.setattr(candidate_authority, "auth_ready", lambda request: True)
    monkeypatch.setattr(candidate_authority, "current_user_id", lambda request: USER)
    with caplog.at_level(logging.WARNING, logger=candidate_authority._LOG.name):
        result = await _candidate_authority(broken=True)._verified_admin_subject(SimpleNamespace())
    assert result is None
    entry = _only_entry(
        caplog, candidate_authority._LOG.name,
        event="b66_saved_skill_candidate_authority", stage="verified_admin_subject")
    assert entry["at"].endswith(":admin_check")


async def test_candidate_authority_admin_success_stays_silent(monkeypatch, caplog):
    monkeypatch.setattr(candidate_authority, "auth_ready", lambda request: True)
    monkeypatch.setattr(candidate_authority, "current_user_id", lambda request: USER)
    with caplog.at_level(logging.WARNING, logger=candidate_authority._LOG.name):
        result = await _candidate_authority()._verified_admin_subject(SimpleNamespace())
    assert result == USER
    assert _records(caplog, candidate_authority._LOG.name) == []


# --- app_factory_health_static: admin-only health detail admission ------------------

def _health_request(store):
    return SimpleNamespace(
        headers={"x-forwarded-for": "198.51.100.7"},
        client=SimpleNamespace(host="203.0.113.9"),
        app=SimpleNamespace(state=SimpleNamespace(b66_member_admin_store=store)),
    )


async def test_health_detail_admin_failure_logs_and_returns_false(monkeypatch, caplog):
    monkeypatch.setattr(auth_routes, "current_user_id", lambda request: USER)
    store = SimpleNamespace(is_google_admin=_broken)
    with caplog.at_level(logging.WARNING, logger=app_factory_health_static._LOG.name):
        result = await app_factory_health_static._health_detail_allowed(
            _health_request(store))
    assert result is False
    entry = _only_entry(
        caplog, app_factory_health_static._LOG.name,
        event="app_factory_health_static", stage="health_detail_allowed")
    assert entry["at"].endswith(":_broken")


async def test_health_detail_admin_success_stays_silent(monkeypatch, caplog):
    async def is_google_admin(user_id):
        return user_id == USER

    monkeypatch.setattr(auth_routes, "current_user_id", lambda request: USER)
    store = SimpleNamespace(is_google_admin=is_google_admin)
    with caplog.at_level(logging.WARNING, logger=app_factory_health_static._LOG.name):
        result = await app_factory_health_static._health_detail_allowed(
            _health_request(store))
    assert result is True
    assert _records(caplog, app_factory_health_static._LOG.name) == []


# --- connector_gateway_first_pairing_tls_review: verify -----------------------------

PAIRING_URL = "https://chat.padiem.net" + first_pairing.CONNECTOR_GATEWAY_WSS_PATH
PAIRING_SCOPE = {
    "type": "websocket", "scheme": "wss",
    "path": first_pairing.CONNECTOR_GATEWAY_WSS_PATH,
    "raw_path": first_pairing.CONNECTOR_GATEWAY_WSS_PATH.encode("ascii"),
    "query_string": b"",
}


def _first_pairing_verifier():
    request = SimpleNamespace(
        url=PAIRING_URL, method="GET", headers={}, cf={"tlsVersion": "TLSv1.3"})
    return first_pairing.CloudflareFirstPairingTlsTransportReview(
        incoming_worker_request=request, source_review_authorized=True)


class _BrokenScopeWebSocket:
    @property
    def scope(self):
        raise RuntimeError(BODY)


async def test_first_pairing_verify_failure_logs_and_returns_false(caplog):
    with caplog.at_level(logging.WARNING, logger=first_pairing._LOG.name):
        result = await _first_pairing_verifier().verify(_BrokenScopeWebSocket())
    assert result is False
    entry = _only_entry(
        caplog, first_pairing._LOG.name,
        event="connector_gateway_first_pairing_tls_review", stage="verify")
    assert entry["at"].endswith(":scope")


async def test_first_pairing_verify_success_stays_silent(caplog):
    websocket = SimpleNamespace(scope=dict(PAIRING_SCOPE), headers={})
    with caplog.at_level(logging.WARNING, logger=first_pairing._LOG.name):
        result = await _first_pairing_verifier().verify(websocket)
    assert result is True
    assert _records(caplog, first_pairing._LOG.name) == []


# --- connector_gateway_tls_ingress_source_review: verify ----------------------------

def _mtls_verifier():
    request = SimpleNamespace(
        url="https://chat.padiem.net" + tls_ingress.CONNECTOR_GATEWAY_WSS_PATH,
        headers={},
        cf={"tlsClientAuth": {
            "certPresented": "1", "certVerified": "SUCCESS", "certRevoked": "0",
            "certFingerprintSHA256": "a" * 64,
        }},
    )
    return tls_ingress.CloudflareMtlsIngressSourceReview(
        incoming_worker_request=request,
        approved_sha256_fingerprints=frozenset({"a" * 64}),
        source_review_authorized=True,
    )


async def test_tls_ingress_verify_failure_logs_and_returns_false(caplog):
    with caplog.at_level(logging.WARNING, logger=tls_ingress._LOG.name):
        result = await _mtls_verifier().verify(_BrokenScopeWebSocket())
    assert result is False
    entry = _only_entry(
        caplog, tls_ingress._LOG.name,
        event="connector_gateway_tls_ingress_source_review", stage="verify")
    assert entry["at"].endswith(":scope")


async def test_tls_ingress_verify_success_stays_silent(caplog):
    websocket = SimpleNamespace(scope=dict(PAIRING_SCOPE), headers={})
    with caplog.at_level(logging.WARNING, logger=tls_ingress._LOG.name):
        result = await _mtls_verifier().verify(websocket)
    assert result is True
    assert _records(caplog, tls_ingress._LOG.name) == []


# --- connector_native_pc_gateway_port: bootstrap lease authentication ----------------

def _native_gateway(call):
    gateway = object.__new__(native_gateway.CanonicalNativePcTrustedGateway)
    gateway._verified = SimpleNamespace(
        request_ref="request.1", challenge_id=CHALLENGE, device_id=DEVICE)
    gateway._lease = handoff.GatewayBootstrapLease(
        lease_ref=LEASE, challenge_id=CHALLENGE, device_id=DEVICE,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=2))
    gateway._used = False
    gateway._call = call
    return gateway


async def test_native_gateway_lease_auth_failure_logs_and_returns_false(caplog):
    gateway = _native_gateway(_broken)
    with caplog.at_level(logging.WARNING, logger=native_gateway._LOG.name):
        result = await gateway.authenticate_bootstrap_lease(
            lease=gateway._lease, challenge_id=CHALLENGE, device_id=DEVICE)
    assert result is False
    entry = _only_entry(
        caplog, native_gateway._LOG.name,
        event="connector_native_pc_gateway_port", stage="authenticate_bootstrap_lease")
    assert entry["at"].endswith(":_broken")


async def test_native_gateway_lease_auth_success_stays_silent(caplog):
    async def call(method, payload):
        return {
            "request_ref": "request.1", "challenge_id": CHALLENGE,
            "device_id": DEVICE, "lease_ref": LEASE,
            "authenticated": True, "credential_issued": False,
        }

    gateway = _native_gateway(call)
    with caplog.at_level(logging.WARNING, logger=native_gateway._LOG.name):
        result = await gateway.authenticate_bootstrap_lease(
            lease=gateway._lease, challenge_id=CHALLENGE, device_id=DEVICE)
    assert result is True
    assert _records(caplog, native_gateway._LOG.name) == []


# --- connector_owner_setup_page: signed B54 owner check -----------------------------

def _signed_session():
    now = datetime.now(timezone.utc)
    return AuthSessionSnapshot(
        session_id="session.owner.1", product_id="b54-padiem-claw",
        subject=CanonicalSubjectRef(
            subject_type=SubjectType.USER, subject_id="subject.owner.1"),
        issued_at=now - timedelta(minutes=1),
        expires_at=now + timedelta(hours=1),
        state=AuthSessionState.ACTIVE, tenant_id="tenant.1",
    )


async def test_owner_setup_signed_owner_failure_logs_and_returns_false(monkeypatch, caplog):
    monkeypatch.setattr(owner_setup, "auth_ready", lambda request: True)
    monkeypatch.setattr(owner_setup, "current_user_id", lambda request: USER)
    monkeypatch.setattr(
        owner_setup, "resolve_current_b54_canonical_session", _broken)
    with caplog.at_level(logging.WARNING, logger=owner_setup._LOG.name):
        result = await owner_setup._signed_b54_owner(SimpleNamespace())
    assert result is False
    entry = _only_entry(
        caplog, owner_setup._LOG.name,
        event="connector_owner_setup_page", stage="signed_b54_owner")
    assert entry["at"].endswith(":_broken")


async def test_owner_setup_signed_owner_success_stays_silent(monkeypatch, caplog):
    async def bridge(request):
        return SimpleNamespace(product_user_id=USER, auth_session=_signed_session())

    monkeypatch.setattr(owner_setup, "auth_ready", lambda request: True)
    monkeypatch.setattr(owner_setup, "current_user_id", lambda request: USER)
    monkeypatch.setattr(owner_setup, "resolve_current_b54_canonical_session", bridge)
    with caplog.at_level(logging.WARNING, logger=owner_setup._LOG.name):
        result = await owner_setup._signed_b54_owner(SimpleNamespace())
    assert result is True
    assert _records(caplog, owner_setup._LOG.name) == []


# --- canonical_connector_gateway_handoff: ACK sender verification -------------------

def _handoff(gateway_auth):
    hand = object.__new__(handoff.CanonicalGatewayProtectedHandoff)
    hand._gateway = SimpleNamespace(authenticate_ack_sender=gateway_auth)
    hand._ack = ack = object()
    hand._lease = handoff.GatewayBootstrapLease(
        lease_ref=LEASE, challenge_id=CHALLENGE, device_id=DEVICE,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=2))
    hand._used = True
    hand._lease_live = lambda: True
    return hand, ack


async def test_handoff_ack_auth_failure_logs_and_returns_false(caplog):
    hand, ack = _handoff(_broken)
    with caplog.at_level(logging.WARNING, logger=handoff._LOG.name):
        result = await hand.verify_authenticated_ack(
            challenge_id=CHALLENGE, device_id=DEVICE, ack=ack)
    assert result is False
    entry = _only_entry(
        caplog, handoff._LOG.name,
        event="canonical_connector_gateway_handoff", stage="verify_authenticated_ack")
    assert entry["at"].endswith(":_broken")


async def test_handoff_ack_auth_success_stays_silent(caplog):
    async def authenticated(*, lease, ack):
        return True

    hand, ack = _handoff(authenticated)
    with caplog.at_level(logging.WARNING, logger=handoff._LOG.name):
        result = await hand.verify_authenticated_ack(
            challenge_id=CHALLENGE, device_id=DEVICE, ack=ack)
    assert result is True
    assert _records(caplog, handoff._LOG.name) == []


# --- history_store_core: orphan original deletion decision --------------------------

def _history_core(first):
    store = object.__new__(history_store_core.StoreCore)
    store._first = first
    store.deleted = []

    async def delete_keys(keys):
        store.deleted.extend(keys)

    store._delete_full_keys = delete_keys
    return store


async def test_orphan_original_read_failure_logs_and_skips_delete(caplog):
    store = _history_core(_broken)
    with caplog.at_level(logging.WARNING, logger=history_store_core._LOG.name):
        result = await store._delete_orphan_full_keys([("msg_1", "key.1")])
    assert result is None
    assert store.deleted == []
    entry = _only_entry(
        caplog, history_store_core._LOG.name,
        event="history_store_core", stage="delete_orphan_full_keys")
    assert entry["at"].endswith(":_broken")


async def test_orphan_original_missing_row_deletes_without_warning(caplog):
    async def missing(sql, message_id):
        return None

    store = _history_core(missing)
    with caplog.at_level(logging.WARNING, logger=history_store_core._LOG.name):
        result = await store._delete_orphan_full_keys([("msg_1", "key.1")])
    assert result is None
    assert store.deleted == ["key.1"]
    assert _records(caplog, history_store_core._LOG.name) == []
