"""#10034 account deletion cleanup: swallowed failures leave one log line.

The six sites around the post-deletion revocation record and cache
invalidations keep their old answer; each failure and normal path is checked
through the actual self-service route and the signed internal RPC.
"""
from __future__ import annotations

import json
import logging

from app import account_deletion
from app import auth_validation_cache
from app import config
from app import pc_scope_cache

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

BODY = "synthetic-private-failure-marker"
LOGGER = account_deletion._LOG.name


def _records(caplog):
    return [record for record in caplog.records if record.name == LOGGER]


def _only_entry(caplog, *, stage, exception="RuntimeError"):
    records = _records(caplog)
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    message = records[0].getMessage()
    assert BODY not in message
    entry = json.loads(message)
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert (entry["event"], entry["stage"], entry["exception"]) == (
        "account_deletion", stage, exception)
    return entry


async def _broken(*args, **kwargs):
    raise RuntimeError(BODY)


def _broken_sync(*args, **kwargs):
    raise RuntimeError(BODY)


def _enable_local_verify(monkeypatch):
    monkeypatch.setattr(config, "session_local_verify_enabled", lambda settings=None: True)


def _attach_auth_cache(app, db):
    if getattr(app.state, "auth_validation_cache", None) is None:
        app.state.auth_validation_cache = auth_validation_cache.SqliteAuthValidationCache(db)
    return app


def _self_delete_app(db):
    app, settings = build_app(db)
    return _attach_auth_cache(app, db), settings


def _post_account_delete(app, settings, uid):
    return call(
        app, settings, "POST", "/api/account/delete",
        token=token_for(settings, uid),
        body={"confirm": DELETER_EMAIL},
        origin=BASE,
    )


def _rpc_app(db):
    app, _ = build_app(db, password_rpc_secret=PASSWORD_RPC_SECRET)
    return _attach_auth_cache(app, db)


def _post_account_delete_rpc(app, uid):
    return _signed_internal_delete_call(app, {"product_user_id": uid})


def _assert_self_deleted(response, db, uid):
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert set(body["cleanup"]) == {
        "complete", "pending", "shared_login_pending"}
    assert body["cleanup"]["shared_login_pending"] is False
    assert db.conn.execute(
        "SELECT id FROM users WHERE id = ?", (uid,)).fetchone() is None


def _assert_rpc_deleted(response, db, uid):
    assert response.status_code == 200, response.text
    assert response.json() == {
        "ok": True, "deleted": True, "already_deleted": False}
    assert db.conn.execute(
        "SELECT id FROM users WHERE id = ?", (uid,)).fetchone() is None


# --- self-service: record_auth_revocation -----------------------------------

def test_account_delete_record_revocation_failure_logs(monkeypatch, caplog):
    db, accounts = seed_db()
    uid = accounts["deleter"]
    app, settings = _self_delete_app(db)
    _enable_local_verify(monkeypatch)
    monkeypatch.setattr(auth_validation_cache, "record_auth_revocation", _broken)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = _post_account_delete(app, settings, uid)
    _assert_self_deleted(response, db, uid)
    entry = _only_entry(
        caplog, stage="account_delete_record_revocation")
    assert entry["at"].endswith(":_broken")


def test_account_delete_record_revocation_success_is_silent(monkeypatch, caplog):
    db, accounts = seed_db()
    uid = accounts["deleter"]
    app, settings = _self_delete_app(db)
    _enable_local_verify(monkeypatch)
    calls = []
    original = auth_validation_cache.record_auth_revocation

    async def spy(request, **kwargs):
        calls.append(kwargs)
        return await original(request, **kwargs)

    monkeypatch.setattr(auth_validation_cache, "record_auth_revocation", spy)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = _post_account_delete(app, settings, uid)
    _assert_self_deleted(response, db, uid)
    assert len(calls) == 1
    assert calls[0]["user_ids"] == (uid,)
    assert calls[0]["permanent"] is True
    assert _records(caplog) == []


# --- self-service: invalidate_auth_cache ------------------------------------

def test_account_delete_invalidate_auth_cache_failure_logs(monkeypatch, caplog):
    db, accounts = seed_db()
    uid = accounts["deleter"]
    app, settings = _self_delete_app(db)

    async def fail_user_invalidation(
            request, *, user_id, session_id=None, confirm_generation=False):
        if session_id is None:
            raise RuntimeError(BODY)
        return None

    monkeypatch.setattr(
        auth_validation_cache, "invalidate_auth_cache", fail_user_invalidation)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = _post_account_delete(app, settings, uid)
    _assert_self_deleted(response, db, uid)
    entry = _only_entry(
        caplog, stage="account_delete_invalidate_auth_cache")
    assert entry["at"].endswith(":fail_user_invalidation")


def test_account_delete_invalidate_auth_cache_success_is_silent(monkeypatch, caplog):
    db, accounts = seed_db()
    uid = accounts["deleter"]
    app, settings = _self_delete_app(db)
    calls = []
    original = auth_validation_cache.invalidate_auth_cache

    async def spy(request, *, user_id, session_id=None, confirm_generation=False):
        calls.append((user_id, session_id))
        return await original(
            request, user_id=user_id, session_id=session_id,
            confirm_generation=confirm_generation)

    monkeypatch.setattr(auth_validation_cache, "invalidate_auth_cache", spy)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = _post_account_delete(app, settings, uid)
    _assert_self_deleted(response, db, uid)
    assert (uid, None) in calls
    assert _records(caplog) == []


# --- self-service: invalidate_owner_scope -----------------------------------

def test_account_delete_invalidate_owner_scope_failure_logs(monkeypatch, caplog):
    db, accounts = seed_db()
    uid = accounts["deleter"]
    app, settings = _self_delete_app(db)
    calls = []

    def fail_after_first(owner_id, **kwargs):
        calls.append(owner_id)
        if len(calls) >= 2:
            raise RuntimeError(BODY)

    monkeypatch.setattr(pc_scope_cache, "invalidate_owner_scope", fail_after_first)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = _post_account_delete(app, settings, uid)
    _assert_self_deleted(response, db, uid)
    entry = _only_entry(
        caplog, stage="account_delete_invalidate_owner_scope")
    assert entry["at"].endswith(":fail_after_first")


def test_account_delete_invalidate_owner_scope_success_is_silent(monkeypatch, caplog):
    db, accounts = seed_db()
    uid = accounts["deleter"]
    app, settings = _self_delete_app(db)
    calls = []
    original = pc_scope_cache.invalidate_owner_scope

    def spy(owner_id, **kwargs):
        calls.append(owner_id)
        return original(owner_id, **kwargs)

    monkeypatch.setattr(pc_scope_cache, "invalidate_owner_scope", spy)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = _post_account_delete(app, settings, uid)
    _assert_self_deleted(response, db, uid)
    assert uid in calls
    assert _records(caplog) == []


# --- signed RPC: record_auth_revocation -------------------------------------

def test_chat_rpc_record_revocation_failure_logs(monkeypatch, caplog):
    db, accounts = seed_db()
    uid = accounts["deleter"]
    app = _rpc_app(db)
    _enable_local_verify(monkeypatch)
    monkeypatch.setattr(auth_validation_cache, "record_auth_revocation", _broken)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = _post_account_delete_rpc(app, uid)
    _assert_rpc_deleted(response, db, uid)
    entry = _only_entry(caplog, stage="chat_rpc_record_revocation")
    assert entry["at"].endswith(":_broken")


def test_chat_rpc_record_revocation_success_is_silent(monkeypatch, caplog):
    db, accounts = seed_db()
    uid = accounts["deleter"]
    app = _rpc_app(db)
    _enable_local_verify(monkeypatch)
    calls = []
    original = auth_validation_cache.record_auth_revocation

    async def spy(request, **kwargs):
        calls.append(kwargs)
        return await original(request, **kwargs)

    monkeypatch.setattr(auth_validation_cache, "record_auth_revocation", spy)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = _post_account_delete_rpc(app, uid)
    _assert_rpc_deleted(response, db, uid)
    assert len(calls) == 1
    assert calls[0]["user_ids"] == (uid,)
    assert calls[0]["permanent"] is True
    assert _records(caplog) == []


# --- signed RPC: invalidate_auth_cache --------------------------------------

def test_chat_rpc_invalidate_auth_cache_failure_logs(monkeypatch, caplog):
    db, accounts = seed_db()
    uid = accounts["deleter"]
    app = _rpc_app(db)
    monkeypatch.setattr(auth_validation_cache, "invalidate_auth_cache", _broken)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = _post_account_delete_rpc(app, uid)
    _assert_rpc_deleted(response, db, uid)
    entry = _only_entry(caplog, stage="chat_rpc_invalidate_auth_cache")
    assert entry["at"].endswith(":_broken")


def test_chat_rpc_invalidate_auth_cache_success_is_silent(monkeypatch, caplog):
    db, accounts = seed_db()
    uid = accounts["deleter"]
    app = _rpc_app(db)
    calls = []
    original = auth_validation_cache.invalidate_auth_cache

    async def spy(request, *, user_id, session_id=None, confirm_generation=False):
        calls.append((user_id, session_id))
        return await original(
            request, user_id=user_id, session_id=session_id,
            confirm_generation=confirm_generation)

    monkeypatch.setattr(auth_validation_cache, "invalidate_auth_cache", spy)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = _post_account_delete_rpc(app, uid)
    _assert_rpc_deleted(response, db, uid)
    assert (uid, None) in calls
    assert _records(caplog) == []


# --- signed RPC: invalidate_owner_scope -------------------------------------

def test_chat_rpc_invalidate_owner_scope_failure_logs(monkeypatch, caplog):
    db, accounts = seed_db()
    uid = accounts["deleter"]
    app = _rpc_app(db)
    monkeypatch.setattr(pc_scope_cache, "invalidate_owner_scope", _broken_sync)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = _post_account_delete_rpc(app, uid)
    _assert_rpc_deleted(response, db, uid)
    entry = _only_entry(caplog, stage="chat_rpc_invalidate_owner_scope")
    assert entry["at"].endswith(":_broken_sync")


def test_chat_rpc_invalidate_owner_scope_success_is_silent(monkeypatch, caplog):
    db, accounts = seed_db()
    uid = accounts["deleter"]
    app = _rpc_app(db)
    calls = []
    original = pc_scope_cache.invalidate_owner_scope

    def spy(owner_id, **kwargs):
        calls.append(owner_id)
        return original(owner_id, **kwargs)

    monkeypatch.setattr(pc_scope_cache, "invalidate_owner_scope", spy)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = _post_account_delete_rpc(app, uid)
    _assert_rpc_deleted(response, db, uid)
    assert uid in calls
    assert _records(caplog) == []
