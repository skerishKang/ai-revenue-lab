"""#10034 chat remaining batch 1: 10 swallowed failures log kind and place only."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app import account_skill_trash_purge
from app import android_auth_routes
from app import approved_memory_purge
from app import auth_abuse
from app import auth_routes
from app import auth_validation_cache

USER = "usr_" + "a" * 32
BODY = "synthetic-private-failure-marker"
NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)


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


async def _quiet(*args, **kwargs):
    return None


class _Stmt:
    def __init__(self, binding, sql):
        self._binding = binding
        self._sql = sql

    def bind(self, *args):
        self._args = args
        return self

    async def run(self):
        return await self._binding.run(self._sql)


class _Binding:
    def __init__(self, handler):
        self._handler = handler

    def prepare(self, sql):
        return _Stmt(self, sql)

    async def run(self, sql):
        return await self._handler(sql)


# --- account_skill_trash_purge._release_claim ----------------------------------------

async def test_account_skill_release_claim_failure_logs(caplog):
    binding = _Binding(_broken)
    with caplog.at_level(logging.WARNING, logger=account_skill_trash_purge._LOG.name):
        result = await account_skill_trash_purge._release_claim(
            binding, {"id": "skill.1", "user_id": USER}, "2026-12-19T00:00:00Z")
    assert result is None
    entry = _only_entry(
        caplog, account_skill_trash_purge._LOG.name,
        event="account_skill_trash_purge", stage="release_claim")
    assert entry["at"].endswith(":_broken")


async def test_account_skill_release_claim_success_is_silent(caplog):
    binding = _Binding(_quiet)
    with caplog.at_level(logging.WARNING, logger=account_skill_trash_purge._LOG.name):
        result = await account_skill_trash_purge._release_claim(
            binding, {"id": "skill.1", "user_id": USER}, "2026-12-19T00:00:00Z")
    assert result is None
    assert _records(caplog, account_skill_trash_purge._LOG.name) == []


# --- android_auth_routes.bind_android_handoff_user -----------------------------------

def _android_request(store):
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(android_handoff_store=store)),
        headers={}, cookies={},
    )


async def test_android_bind_user_failure_logs_and_returns_false(caplog):
    store = SimpleNamespace(bind_user=_broken)
    with caplog.at_level(logging.WARNING, logger=android_auth_routes._LOG.name):
        result = await android_auth_routes.bind_android_handoff_user(
            _android_request(store), "handoff.1", USER)
    assert result is False
    entry = _only_entry(
        caplog, android_auth_routes._LOG.name,
        event="android_auth_routes", stage="bind_android_handoff_user")
    assert entry["at"].endswith(":_broken")


async def test_android_bind_user_success_is_silent(caplog):
    async def bind_user(handoff_id, *, user_id, now_iso, canonical_session_id):
        assert (handoff_id, user_id) == ("handoff.1", USER)
        return True

    store = SimpleNamespace(bind_user=bind_user)
    with caplog.at_level(logging.WARNING, logger=android_auth_routes._LOG.name):
        result = await android_auth_routes.bind_android_handoff_user(
            _android_request(store), "handoff.1", USER)
    assert result is True
    assert _records(caplog, android_auth_routes._LOG.name) == []


# --- approved_memory_purge.purge_expired_approved_memories ---------------------------

_OLD = (NOW - timedelta(days=90)).isoformat().replace("+00:00", "Z")


async def _memory_handler(sql, *, delete_broken):
    if sql.startswith("SELECT"):
        return {"results": [{
            "id": "memory.1", "user_id": USER, "workspace_id": "ws.1",
            "deleted_at": _OLD, "purging_at": None,
        }]}
    if sql.startswith("UPDATE claw_approved_memory SET purging_at=?"):
        return {"meta": {"changes": 1}}
    if sql.startswith("DELETE"):
        if delete_broken:
            await _broken()
        return {"meta": {"changes": 1}}
    if sql.startswith("UPDATE claw_approved_memory SET purging_at=NULL"):
        if delete_broken:
            await _broken()
        return {"meta": {"changes": 1}}
    raise AssertionError("unexpected sql")


async def test_approved_memory_release_failure_logs(caplog):
    async def handler(sql):
        return await _memory_handler(sql, delete_broken=True)

    with caplog.at_level(logging.WARNING, logger=approved_memory_purge._LOG.name):
        result = await approved_memory_purge.purge_expired_approved_memories(
            _Binding(handler), now=NOW)
    assert result == {"memories": 0, "failed_keys": 1}
    entry = _only_entry(
        caplog, approved_memory_purge._LOG.name,
        event="approved_memory_purge", stage="purge_expired_approved_memories")
    assert entry["at"].endswith(":_broken")


async def test_approved_memory_purge_success_is_silent(caplog):
    async def handler(sql):
        return await _memory_handler(sql, delete_broken=False)

    with caplog.at_level(logging.WARNING, logger=approved_memory_purge._LOG.name):
        result = await approved_memory_purge.purge_expired_approved_memories(
            _Binding(handler), now=NOW)
    assert result == {"memories": 1, "failed_keys": 0}
    assert _records(caplog, approved_memory_purge._LOG.name) == []


# --- auth_abuse.D1AuthAbuseStore.record_failure --------------------------------------

class _AbuseDb:
    def __init__(self, cleanup_broken):
        self._cleanup_broken = cleanup_broken

    def prepare(self, sql):
        return _Stmt(self, sql)

    async def batch(self, statements):
        assert len(statements) == 3
        return [{"results": [{"failure_count": 1}]} for _ in statements]

    async def run(self, sql):
        assert sql.startswith("DELETE FROM auth_login_abuse_buckets")
        if self._cleanup_broken:
            await _broken()
        return {"meta": {"changes": 1}}


async def _record_failure(store):
    return await store.record_failure(
        identifier_key="ik", network_key="nk", day_bucket="2026-12-19T00:00:00Z",
        identifier_limit=5, network_limit=50, global_limit=10000,
        updated_at="2026-12-19T12:00:00Z",
    )


async def test_auth_abuse_record_cleanup_failure_logs_and_returns_window(caplog):
    store = auth_abuse.D1AuthAbuseStore(_AbuseDb(cleanup_broken=True))
    with caplog.at_level(logging.WARNING, logger=auth_abuse._LOG.name):
        window = await _record_failure(store)
    assert window.identifier_failures == 1
    assert window.identifier_admitted is True
    entry = _only_entry(
        caplog, auth_abuse._LOG.name,
        event="auth_abuse", stage="record_failure")
    assert entry["at"].endswith(":_broken")


async def test_auth_abuse_record_cleanup_success_is_silent(caplog):
    store = auth_abuse.D1AuthAbuseStore(_AbuseDb(cleanup_broken=False))
    with caplog.at_level(logging.WARNING, logger=auth_abuse._LOG.name):
        window = await _record_failure(store)
    assert window.identifier_failures == 1
    assert _records(caplog, auth_abuse._LOG.name) == []


# --- auth_abuse.AuthAbuseGate.record_failure_window ----------------------------------

def _gate(store):
    settings = SimpleNamespace(session_secret="synthetic-hmac-key")
    return auth_abuse.AuthAbuseGate(settings, store, clock=lambda: NOW)


async def test_auth_abuse_gate_store_failure_logs_and_returns_unavailable(caplog):
    gate = _gate(SimpleNamespace(record_failure=_broken))
    with caplog.at_level(logging.WARNING, logger=auth_abuse._LOG.name):
        window = await gate.record_failure_window(identifier="synthetic-id", raw_ip=None)
    assert window is auth_abuse.UNAVAILABLE_WINDOW
    entry = _only_entry(
        caplog, auth_abuse._LOG.name,
        event="auth_abuse", stage="record_failure_window")
    assert entry["at"].endswith(":_broken")


async def test_auth_abuse_gate_store_success_is_silent(caplog):
    ok_window = auth_abuse.AuthAbuseWindow(
        identifier_failures=1, identifier_admitted=True,
        network_admitted=True, global_admitted=True, reason="normal",
    )

    async def record_failure(**kwargs):
        return ok_window

    gate = _gate(SimpleNamespace(record_failure=record_failure))
    with caplog.at_level(logging.WARNING, logger=auth_abuse._LOG.name):
        window = await gate.record_failure_window(identifier="synthetic-id", raw_ip=None)
    assert window is ok_window
    assert _records(caplog, auth_abuse._LOG.name) == []


# --- auth_routes._revoke_all_canonical_sessions --------------------------------------

def _auth_request(**state):
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(**state)),
        headers={}, cookies={},
    )


def _authority():
    return SimpleNamespace(revoke_all_auth_sessions=_quiet, revoke_auth_session=_quiet)


async def test_revoke_all_cache_failure_logs_and_reports_failed(monkeypatch, caplog):
    monkeypatch.setattr(auth_validation_cache, "invalidate_auth_cache", _broken)
    request = _auth_request(control_plane_identity_authority=_authority())
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        result = await auth_routes._revoke_all_canonical_sessions(
            request, user_id=USER, strict=True)
    assert result == "session_revocation_failed"
    entry = _only_entry(
        caplog, auth_routes._LOG.name,
        event="auth_routes", stage="revoke_all_canonical_sessions")
    assert entry["at"].endswith(":_broken")


async def test_revoke_all_success_is_silent(monkeypatch, caplog):
    async def ok(*args, **kwargs):
        return None

    monkeypatch.setattr(auth_validation_cache, "invalidate_auth_cache", ok)
    request = _auth_request(control_plane_identity_authority=_authority())
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        result = await auth_routes._revoke_all_canonical_sessions(
            request, user_id=USER, strict=True)
    assert result is None
    assert _records(caplog, auth_routes._LOG.name) == []


# --- auth_routes.end_sessions_for_credential_reset -----------------------------------

async def test_end_sessions_local_failure_logs_and_reports_failed(monkeypatch, caplog):
    monkeypatch.setattr(auth_validation_cache, "record_auth_revocation", _broken)
    request = _auth_request(settings=SimpleNamespace(local_verify_enabled=True))
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        result = await auth_routes.end_sessions_for_credential_reset(
            request, user_id=USER)
    assert result == "session_revocation_failed"
    entry = _only_entry(
        caplog, auth_routes._LOG.name,
        event="auth_routes", stage="end_sessions_for_credential_reset")
    assert entry["at"].endswith(":_broken")


async def test_end_sessions_local_success_is_silent(monkeypatch, caplog):
    async def ok(*args, **kwargs):
        return None

    monkeypatch.setattr(auth_validation_cache, "record_auth_revocation", ok)
    monkeypatch.setattr(auth_validation_cache, "invalidate_auth_cache", ok)
    request = _auth_request(settings=SimpleNamespace(local_verify_enabled=True))
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        result = await auth_routes.end_sessions_for_credential_reset(
            request, user_id=USER)
    assert result is None
    assert _records(caplog, auth_routes._LOG.name) == []


# --- auth_routes._account_method -----------------------------------------------------

async def test_account_method_lookup_failure_logs_and_returns_unknown(caplog):
    store = SimpleNamespace(find_password_credential_by_user_id=_broken)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        result = await auth_routes._account_method(store, USER)
    assert result == "unknown"
    entry = _only_entry(
        caplog, auth_routes._LOG.name,
        event="auth_routes", stage="account_method")
    assert entry["at"].endswith(":_broken")


async def test_account_method_lookup_success_is_silent(caplog):
    async def find(user_id):
        assert user_id == USER
        return object()

    store = SimpleNamespace(find_password_credential_by_user_id=find)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        result = await auth_routes._account_method(store, USER)
    assert result == "password"
    assert _records(caplog, auth_routes._LOG.name) == []


# --- auth_routes._write_identity_shadow_after_login ----------------------------------

def _bridged():
    return SimpleNamespace(auth_session=SimpleNamespace(
        product_id="b54-padiem-chat", session_id="sid.1"))


async def _shadow_args(monkeypatch):
    async def bridge(*args, **kwargs):
        return _bridged()

    monkeypatch.setattr(auth_routes, "bridge_trusted_product_auth", bridge)
    return dict(
        product_user_id=USER, provider="google", provider_subject="sub.1",
        authenticated_at=NOW, expires_at=NOW + timedelta(hours=1),
    )


async def test_identity_shadow_cleanup_failure_logs_and_still_raises(monkeypatch, caplog):
    authority = SimpleNamespace(revoke_auth_session=_broken)
    request = _auth_request(
        control_plane_identity_authority=authority,
        identity_shadow_store=SimpleNamespace(save_projection=_broken),
    )
    kwargs = await _shadow_args(monkeypatch)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        with pytest.raises(auth_routes.CanonicalSessionEstablishmentFailed):
            await auth_routes._write_identity_shadow_after_login(request, **kwargs)
    entry = _only_entry(
        caplog, auth_routes._LOG.name,
        event="auth_routes", stage="write_identity_shadow_after_login")
    assert entry["at"].endswith(":_broken")


async def test_identity_shadow_success_is_silent(monkeypatch, caplog):
    async def save(projection):
        assert projection.auth_session.session_id == "sid.1"

    request = _auth_request(
        control_plane_identity_authority=_authority(),
        identity_shadow_store=SimpleNamespace(save_projection=save),
    )
    kwargs = await _shadow_args(monkeypatch)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        result = await auth_routes._write_identity_shadow_after_login(request, **kwargs)
    assert result == "sid.1"
    assert _records(caplog, auth_routes._LOG.name) == []


# --- auth_routes._decoy_failure_window -----------------------------------------------

async def test_decoy_failure_window_failure_logs(caplog):
    gate = SimpleNamespace(record_failure_window=_broken)
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(auth_abuse_gate=gate)), headers={})
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        result = await auth_routes._decoy_failure_window(request)
    assert result is None
    entry = _only_entry(
        caplog, auth_routes._LOG.name,
        event="auth_routes", stage="decoy_failure_window")
    assert entry["at"].endswith(":_broken")


async def test_decoy_failure_window_success_is_silent(caplog):
    async def record_failure_window(**kwargs):
        return None

    gate = SimpleNamespace(record_failure_window=record_failure_window)
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(auth_abuse_gate=gate)), headers={})
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        result = await auth_routes._decoy_failure_window(request)
    assert result is None
    assert _records(caplog, auth_routes._LOG.name) == []
