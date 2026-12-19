"""#10034 다음 10곳: 삭제·보안 판단과 표시용 실패에 한 줄 기록을 남긴다.

반환값과 동작은 바꾸지 않는다. 각 곳은 오류일 때 event/stage/exception/at
네 필드 한 줄만 남기고, 정상 경로에서는 아무것도 남기지 않는다.
"""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

from app import auth_routes
from app import b54_canonical_session
from app import calendar_projection
from app import connector_worker_webcrypto_verify as webcrypto
from app import file_lane
from app import password_recovery
from app import pc_device_pairing_store
from app import pc_job_liveness
from app import platform_admin_authority
from app import platform_model_authority
from app import shared_profile_provision
from app import usage_exemption

SECRET = "acct-secret-9 S-1-5-21-9999999999-8888888888-7777777777-1001"
USER = "usr_" + "a" * 32
NODE = "node//mesh-pc-01"


def _records(caplog, logger_name):
    return [record for record in caplog.records if record.name == logger_name]


def _only_entry(caplog, logger_name, *, event, stage, exception):
    records = _records(caplog, logger_name)
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    message = records[0].getMessage()
    for leaked in (SECRET, "acct-secret", "S-1-5-21", USER):
        assert leaked not in message
    entry = json.loads(message)
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert (entry["event"], entry["stage"], entry["exception"]) == (event, stage, exception)
    return entry


# --- 하 19: pc_job_liveness._beat -------------------------------------------------------


async def test_presence_beat_failure_logs_and_returns_none(caplog):
    async def broken(device_id):
        raise RuntimeError(SECRET)

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        mesh_device_presence_store=SimpleNamespace(load=broken))))
    with caplog.at_level(logging.WARNING, logger=pc_job_liveness._LOG.name):
        assert await pc_job_liveness._beat(request, NODE) is None
    entry = _only_entry(caplog, pc_job_liveness._LOG.name, event="pc_job_liveness",
                        stage="beat", exception="RuntimeError")
    assert entry["at"].endswith(":broken")


async def test_presence_beat_success_stays_silent(caplog):
    async def load(device_id):
        return {"device_id": device_id, "connected": True}

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        mesh_device_presence_store=SimpleNamespace(load=load))))
    with caplog.at_level(logging.WARNING, logger=pc_job_liveness._LOG.name):
        assert await pc_job_liveness._beat(request, NODE) == {"device_id": NODE, "connected": True}
    assert _records(caplog, pc_job_liveness._LOG.name) == []


# --- 하 20: calendar_projection._safe_call ---------------------------------------------


async def test_calendar_safe_call_failure_logs_and_returns_none(caplog):
    async def broken():
        raise RuntimeError(SECRET)

    with caplog.at_level(logging.WARNING, logger=calendar_projection._LOG.name):
        assert await calendar_projection._safe_call(broken) is None
    entry = _only_entry(caplog, calendar_projection._LOG.name, event="calendar_projection",
                        stage="safe_call", exception="RuntimeError")
    assert entry["at"].endswith(":broken")


async def test_calendar_safe_call_success_stays_silent(caplog):
    async def ok():
        return "calendar"

    with caplog.at_level(logging.WARNING, logger=calendar_projection._LOG.name):
        assert await calendar_projection._safe_call(ok) == "calendar"
    assert _records(caplog, calendar_projection._LOG.name) == []


# --- A: B54 canonical session read ------------------------------------------------------


async def test_b54_canonical_session_failure_logs_and_returns_none(monkeypatch, caplog):
    async def broken(authority, uid):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(auth_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(auth_routes, "current_user_id", lambda request: USER)
    monkeypatch.setattr(b54_canonical_session,
                        "resolve_current_b54_canonical_session_from_authority", broken)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        control_plane_identity_authority=object())))
    with caplog.at_level(logging.WARNING, logger=b54_canonical_session._LOG.name):
        assert await b54_canonical_session.resolve_current_b54_canonical_session(request) is None
    entry = _only_entry(caplog, b54_canonical_session._LOG.name,
                        event="b54_canonical_session",
                        stage="resolve_current_b54_canonical_session",
                        exception="RuntimeError")
    assert entry["at"].endswith(":broken")


async def test_b54_canonical_session_success_stays_silent(monkeypatch, caplog):
    session = object()

    async def ok(authority, uid):
        return session

    monkeypatch.setattr(auth_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(auth_routes, "current_user_id", lambda request: USER)
    monkeypatch.setattr(b54_canonical_session,
                        "resolve_current_b54_canonical_session_from_authority", ok)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        control_plane_identity_authority=object())))
    with caplog.at_level(logging.WARNING, logger=b54_canonical_session._LOG.name):
        assert await b54_canonical_session.resolve_current_b54_canonical_session(request) is session
    assert _records(caplog, b54_canonical_session._LOG.name) == []


# --- A: platform admin authority call ---------------------------------------------------


async def test_platform_admin_authority_call_failure_logs_and_returns_false(caplog):
    async def broken(user_id):
        raise RuntimeError(SECRET)

    authority = SimpleNamespace(check=broken)
    with caplog.at_level(logging.WARNING, logger=platform_admin_authority._LOG.name):
        assert await platform_admin_authority._call(authority, "check", USER) is False
    entry = _only_entry(caplog, platform_admin_authority._LOG.name,
                        event="platform_admin_authority", stage="call",
                        exception="RuntimeError")
    assert entry["at"].endswith(":broken")


async def test_platform_admin_authority_call_success_stays_silent(caplog):
    async def ok(user_id):
        return True

    authority = SimpleNamespace(check=ok)
    with caplog.at_level(logging.WARNING, logger=platform_admin_authority._LOG.name):
        assert await platform_admin_authority._call(authority, "check", USER) is True
    assert _records(caplog, platform_admin_authority._LOG.name) == []


# --- A: platform model admin fresh check ------------------------------------------------


async def test_platform_model_admin_failure_logs_and_returns_false(monkeypatch, caplog):
    async def broken(*, user_id):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(platform_model_authority, "platform_authority_for",
                        lambda request: SimpleNamespace(is_global_model_admin=broken))
    with caplog.at_level(logging.WARNING, logger=platform_model_authority._LOG.name):
        assert await platform_model_authority._is_model_admin_fresh(
            SimpleNamespace(), USER) is False
    entry = _only_entry(caplog, platform_model_authority._LOG.name,
                        event="platform_model_authority", stage="is_model_admin_fresh",
                        exception="RuntimeError")
    assert entry["at"].endswith(":broken")


async def test_platform_model_admin_success_stays_silent(monkeypatch, caplog):
    async def ok(*, user_id):
        return True

    monkeypatch.setattr(platform_model_authority, "platform_authority_for",
                        lambda request: SimpleNamespace(is_global_model_admin=ok))
    with caplog.at_level(logging.WARNING, logger=platform_model_authority._LOG.name):
        assert await platform_model_authority._is_model_admin_fresh(
            SimpleNamespace(), USER) is True
    assert _records(caplog, platform_model_authority._LOG.name) == []


# --- A: managed link mark read ----------------------------------------------------------


async def test_managed_link_read_failure_logs_and_returns_false(caplog):
    store = pc_device_pairing_store.D1PcPairingStore(object())

    async def broken(*args, **kwargs):
        raise RuntimeError(SECRET)

    store._first = broken
    with caplog.at_level(logging.WARNING, logger=pc_device_pairing_store._LOG.name):
        assert await store.is_managed_link(user_id=USER, mesh_node_id=NODE) is False
    entry = _only_entry(caplog, pc_device_pairing_store._LOG.name,
                        event="pc_device_pairing_store", stage="is_managed_link",
                        exception="RuntimeError")
    assert entry["at"].endswith(":broken")


async def test_managed_link_read_success_stays_silent(caplog):
    store = pc_device_pairing_store.D1PcPairingStore(object())

    async def read(*args, **kwargs):
        return {"managed_at": "2026-12-18T00:00:00Z"}

    store._first = read
    with caplog.at_level(logging.WARNING, logger=pc_device_pairing_store._LOG.name):
        assert await store.is_managed_link(user_id=USER, mesh_node_id=NODE) is True
    assert _records(caplog, pc_device_pairing_store._LOG.name) == []


# --- A: worker WebCrypto signature verification -----------------------------------------


def _webcrypto_runtime(verify_result=True):
    class _Subtle:
        async def importKey(self, *args):
            return object()

        async def verify(self, *args):
            return verify_result

    def new(length):
        return [0] * length

    factory = SimpleNamespace(new=new)
    return _Subtle(), factory, lambda values: values


async def test_webcrypto_verify_failure_logs_and_returns_false(caplog):
    def broken_loader():
        raise RuntimeError(SECRET)

    verifier = webcrypto.CloudflareWorkerEd25519Verifier(runtime_loader=broken_loader)
    with caplog.at_level(logging.WARNING, logger=webcrypto._LOG.name):
        assert await verifier.verify_ed25519(
            public_key=b"\x00" * 32, signature=b"\x00" * 64, transcript=b"x") is False
    entry = _only_entry(caplog, webcrypto._LOG.name,
                        event="connector_worker_webcrypto_verify",
                        stage="verify_ed25519", exception="RuntimeError")
    assert entry["at"].endswith(":broken_loader")


async def test_webcrypto_verify_success_stays_silent(caplog):
    verifier = webcrypto.CloudflareWorkerEd25519Verifier(
        runtime_loader=_webcrypto_runtime)
    with caplog.at_level(logging.WARNING, logger=webcrypto._LOG.name):
        assert await verifier.verify_ed25519(
            public_key=b"\x00" * 32, signature=b"\x00" * 64, transcript=b"x") is True
    assert _records(caplog, webcrypto._LOG.name) == []


# --- A: shared profile recovery evidence ------------------------------------------------


def _recovery_request_and_store():
    state = SimpleNamespace(
        settings=SimpleNamespace(email_recovery_enabled=True),
        account_data_db=object(),
    )
    request = SimpleNamespace(app=SimpleNamespace(state=state))

    async def user_row_exists(user_id):
        return False

    store = SimpleNamespace(user_row_exists=user_row_exists)
    return request, store


async def test_shared_profile_recovery_failure_logs_and_returns_false(monkeypatch, caplog):
    async def broken(db, user_id, *, account_id=None):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(password_recovery, "is_recovered_password_user", broken)
    request, store = _recovery_request_and_store()
    with caplog.at_level(logging.WARNING, logger=shared_profile_provision.logger.name):
        assert await shared_profile_provision._recovery_replaces_missing_legacy(
            request, store, USER, "sub_account", "legacy_1", ["pwd"]) is False
    entry = _only_entry(caplog, shared_profile_provision.logger.name,
                        event="shared_profile_provision",
                        stage="recovery_replaces_missing_legacy",
                        exception="RuntimeError")
    assert entry["at"].endswith(":broken")


async def test_shared_profile_recovery_success_stays_silent(monkeypatch, caplog):
    async def ok(db, user_id, *, account_id=None):
        return True

    monkeypatch.setattr(password_recovery, "is_recovered_password_user", ok)
    request, store = _recovery_request_and_store()
    with caplog.at_level(logging.WARNING, logger=shared_profile_provision.logger.name):
        assert await shared_profile_provision._recovery_replaces_missing_legacy(
            request, store, USER, "sub_account", "legacy_1", ["pwd"]) is True
    assert _records(caplog, shared_profile_provision.logger.name) == []


# --- A: paid member usage exemption -----------------------------------------------------


async def test_paid_exemption_failure_logs_and_returns_false(caplog):
    async def broken(user_id):
        raise RuntimeError(SECRET)

    store = SimpleNamespace(runtime_access=broken)
    with caplog.at_level(logging.WARNING, logger=usage_exemption._LOG.name):
        assert await usage_exemption._is_approved_paid_member(store, USER) is False
    entry = _only_entry(caplog, usage_exemption._LOG.name,
                        event="usage_exemption", stage="is_approved_paid_member",
                        exception="RuntimeError")
    assert entry["at"].endswith(":broken")


async def test_paid_exemption_success_stays_silent(caplog):
    async def read(user_id):
        return {"status": "approved", "tier": "plus"}

    store = SimpleNamespace(runtime_access=read)
    with caplog.at_level(logging.WARNING, logger=usage_exemption._LOG.name):
        assert await usage_exemption._is_approved_paid_member(store, USER) is True
    assert _records(caplog, usage_exemption._LOG.name) == []


# --- A: file lane owner check -----------------------------------------------------------


def _owner_request(store):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(history_store=store)))


async def test_file_lane_owner_failure_logs_and_returns_none(monkeypatch, caplog):
    async def broken(user_id):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(file_lane, "auth_ready", lambda request: True)
    monkeypatch.setattr(file_lane, "current_user_id", lambda request: USER)
    request = _owner_request(SimpleNamespace(get_user=broken))
    with caplog.at_level(logging.WARNING, logger=file_lane._LOG.name):
        assert await file_lane.owner(request) is None
    entry = _only_entry(caplog, file_lane._LOG.name, event="file_lane",
                        stage="owner", exception="RuntimeError")
    assert entry["at"].endswith(":broken")


async def test_file_lane_owner_success_stays_silent(monkeypatch, caplog):
    async def get_user(user_id):
        return {"id": user_id}

    monkeypatch.setattr(file_lane, "auth_ready", lambda request: True)
    monkeypatch.setattr(file_lane, "current_user_id", lambda request: USER)
    request = _owner_request(SimpleNamespace(get_user=get_user))
    with caplog.at_level(logging.WARNING, logger=file_lane._LOG.name):
        assert await file_lane.owner(request) == USER
    assert _records(caplog, file_lane._LOG.name) == []
