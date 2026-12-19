"""#10034 chat batch 13: swallowed failures at ten more risky sites log kind and place.

Every site keeps its answer (a refusal stays a refusal, an unknown setting stays unknown).
For every site the failure path leaves exactly one log line with the exception kind and
place, and the normal path leaves none.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app import auth_validation_cache
from app import auth_routes
from app import b14_client
from app import b66_admin_routes
from app import b66_quote_routes
from app import b66_saved_skill_candidate_routes
from app import claw_first_turn_authority
from app import pc_delegation_routes
from app import workspace_storage
from app.auth import create_session_token
from app.history import D1HistoryStore, HistoryConflict
from _support.password_change import (
    CURRENT_PASSWORD,
    NEW_PASSWORD,
    build_app,
    call,
    seed_db,
)
from _support.swallowed_failure_evidence import (
    BODY,
    USER,
    assert_silent,
    broken,
    only_entry,
    request_stub,
    returns,
    returns_value,
)

AUTH_LOG = auth_routes._LOG.name


def _answer(response):
    payload = json.loads(response.body)
    error = payload.get("error")
    code = error.get("code") if isinstance(error, dict) else error
    return response.status_code, code


def _hash(db, user_id):
    return db.conn.execute(
        "SELECT password_hash FROM password_credentials WHERE user_id=?", (user_id,)
    ).fetchone()[0]


# --- 1. auth_routes.password_register ------------------------------------------------

def _register(monkeypatch, register):
    monkeypatch.setattr(D1HistoryStore, "register_password_user", register)
    db, _ids = seed_db()
    app, settings, _authority = build_app(db)
    return call(app, settings, "POST", "/api/auth/password/register", body={
        "email": "newcomer@example.test", "password": NEW_PASSWORD, "name": "Newcomer"})


def test_password_register_save_failure_logs_and_answers_503(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=AUTH_LOG):
        response = _register(monkeypatch, broken)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "auth_storage_error"
    entry = only_entry(
        caplog, AUTH_LOG, event="auth_routes", stage="password_register_save")
    assert entry["at"].endswith(":broken")


def test_password_register_conflict_is_silent(monkeypatch, caplog):
    async def conflict(self, *args, **kwargs):
        raise HistoryConflict()

    with caplog.at_level(logging.WARNING, logger=AUTH_LOG):
        response = _register(monkeypatch, conflict)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "account_exists"
    assert_silent(caplog, AUTH_LOG)


# --- 2. auth_routes.password_login ---------------------------------------------------

def _login(monkeypatch, find=None):
    if find is not None:
        monkeypatch.setattr(D1HistoryStore, "find_password_credential", find)
    db, ids = seed_db()
    app, settings, _authority = build_app(db)
    return call(app, settings, "POST", "/api/auth/password/login", body={
        "identifier": ids["member_email"], "password": "wrong-fixture-value"})


def test_password_login_lookup_failure_logs_and_answers_503(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=AUTH_LOG):
        response = _login(monkeypatch, broken)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "auth_storage_error"
    entry = only_entry(
        caplog, AUTH_LOG, event="auth_routes", stage="password_login_find_credential")
    assert entry["at"].endswith(":broken")


def test_password_login_wrong_password_is_silent(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=AUTH_LOG):
        response = _login(monkeypatch)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_credentials"
    assert_silent(caplog, AUTH_LOG)


# --- 3. auth_routes.password_change --------------------------------------------------

def _change(monkeypatch, update=None):
    if update is not None:
        monkeypatch.setattr(D1HistoryStore, "update_password_credential", update)
    db, ids = seed_db()
    before = _hash(db, ids["member"])
    app, settings, _authority = build_app(db)
    token = create_session_token(
        settings, ids["member"], canonical_session_id="authsession:b62:10034-batch13")
    response = call(app, settings, "POST", "/api/auth/password/change", token=token, body={
        "current_password": CURRENT_PASSWORD, "new_password": NEW_PASSWORD})
    return response, db, ids, before


def test_password_change_save_failure_logs_and_leaves_the_password(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=AUTH_LOG):
        response, db, ids, before = _change(monkeypatch, broken)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "auth_storage_error"
    assert _hash(db, ids["member"]) == before
    entry = only_entry(
        caplog, AUTH_LOG, event="auth_routes", stage="password_change_update_credential")
    assert entry["at"].endswith(":broken")


def test_password_change_success_is_silent(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=AUTH_LOG):
        response, db, ids, before = _change(monkeypatch)
    assert response.status_code == 200, response.text
    assert _hash(db, ids["member"]) != before
    assert_silent(caplog, AUTH_LOG)


# --- 4. b66_admin_routes.b66_admin_member_access -------------------------------------

def _grant_access(monkeypatch, set_access):
    store = SimpleNamespace(set_access=set_access)
    monkeypatch.setattr(b66_admin_routes, "_admin", returns((store, USER, None)))
    monkeypatch.setattr(
        b66_admin_routes, "read_bounded_request_body",
        returns(json.dumps({"status": "approved", "tier": "PLUS",
                            "expected_revision": 1}).encode()))
    monkeypatch.setattr(auth_validation_cache, "invalidate_auth_cache", returns(None))
    request = request_stub(
        method="POST", headers={"content-type": "application/json"},
        path_params={"user_id": "usr_" + "a" * 32})
    return asyncio.run(b66_admin_routes.b66_admin_member_access(request))


def test_member_access_set_failure_logs_and_answers_503(monkeypatch, caplog):
    log = b66_admin_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = _grant_access(monkeypatch, broken)
    assert _answer(response) == (503, "membership_store_unavailable")
    entry = only_entry(caplog, log, event="b66_admin_routes", stage="member_access_set")
    assert entry["at"].endswith(":broken")


def test_member_access_set_success_is_silent(monkeypatch, caplog):
    log = b66_admin_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = _grant_access(monkeypatch, returns({"revision": 2}))
    assert response.status_code == 200
    assert_silent(caplog, log)


# --- 5. b66_quote_routes._member_access ----------------------------------------------

def _member_access(runtime_access):
    request = request_stub(state=SimpleNamespace(
        b66_membership_enforced=True,
        b66_member_admin_store=SimpleNamespace(runtime_access=runtime_access)))
    return asyncio.run(b66_quote_routes._member_access(request, USER))


def test_member_access_read_failure_logs_and_answers_503(caplog):
    log = b66_quote_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        access, response = _member_access(broken)
    assert access is None
    assert _answer(response) == (503, "membership_unavailable")
    entry = only_entry(
        caplog, log, event="b66_quote_routes", stage="member_access_runtime_access")
    assert entry["at"].endswith(":broken")


def test_member_access_read_normal_paths_are_silent(caplog):
    log = b66_quote_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        approved, none = _member_access(returns({"status": "approved", "tier": "PLUS"}))
        refused, response = _member_access(returns(None))
    assert approved["status"] == "approved" and none is None
    assert refused is None and _answer(response) == (403, "membership_approval_required")
    assert_silent(caplog, log)


# --- 6. b66_saved_skill_candidate_routes operator decision ---------------------------

def _operator_decision(monkeypatch, is_google_admin):
    monkeypatch.setattr(b66_saved_skill_candidate_routes, "auth_ready", returns_value(True))
    monkeypatch.setattr(
        b66_saved_skill_candidate_routes, "current_user_id", returns_value(USER))
    request = request_stub(method="POST", state=SimpleNamespace(
        b66_member_admin_store=SimpleNamespace(is_google_admin=is_google_admin)))
    return asyncio.run(
        b66_saved_skill_candidate_routes.b66_saved_skill_candidate_operator_decision(request))


def test_operator_decision_admin_check_failure_logs_and_answers_503(monkeypatch, caplog):
    log = b66_saved_skill_candidate_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = _operator_decision(monkeypatch, broken)
    assert _answer(response) == (503, "operator_unavailable")
    entry = only_entry(
        caplog, log, event="b66_saved_skill_candidate_routes",
        stage="operator_decision_admin_check")
    assert entry["at"].endswith(":broken")


def test_operator_decision_refusal_is_silent(monkeypatch, caplog):
    log = b66_saved_skill_candidate_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = _operator_decision(monkeypatch, returns(False))
    assert _answer(response) == (403, "operator_forbidden")
    assert_silent(caplog, log)


# --- 7. pc_delegation_routes.load_pc_delegation --------------------------------------

UNKNOWN_DELEGATION = {"version": 1, "available": False, "rules": []}


def _load_delegation(load):
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        pc_delegation_store=SimpleNamespace(load=load))))
    return asyncio.run(pc_delegation_routes.load_pc_delegation(request, USER))


def test_load_delegation_failure_logs_and_stays_unknown(caplog):
    log = pc_delegation_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        loaded = _load_delegation(broken)
    assert loaded == UNKNOWN_DELEGATION
    entry = only_entry(
        caplog, log, event="pc_delegation_routes", stage="load_pc_delegation")
    assert entry["at"].endswith(":broken")


def test_load_delegation_stored_snapshot_is_silent(caplog):
    log = pc_delegation_routes._LOG.name
    stored = {"version": 1, "rules": [], "updated_at": "2026-01-01T00:00:00Z"}
    with caplog.at_level(logging.WARNING, logger=log):
        loaded = _load_delegation(returns(stored))
    assert loaded != UNKNOWN_DELEGATION
    assert_silent(caplog, log)


# --- 8. claw_first_turn_authority.complete_first_turn_grant --------------------------

def _complete_grant(settle):
    context = SimpleNamespace(grant_id="grant_synthetic", user_id=USER)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        claw_first_turn_grant_store=SimpleNamespace(settle=settle))))
    asyncio.run(claw_first_turn_authority.complete_first_turn_grant(
        request, context, run_ref="run_synthetic", saved_conversation_id=None))


def test_complete_grant_settle_failure_logs_and_does_not_raise(caplog):
    log = claw_first_turn_authority._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        _complete_grant(broken)
    entry = only_entry(
        caplog, log, event="claw_first_turn_authority",
        stage="complete_first_turn_grant_completed")
    assert entry["at"].endswith(":broken")


def test_complete_grant_settle_success_is_silent(caplog):
    log = claw_first_turn_authority._LOG.name
    calls = []

    async def settle(*args, **kwargs):
        calls.append(args)

    with caplog.at_level(logging.WARNING, logger=log):
        _complete_grant(settle)
    assert [call_args[2] for call_args in calls] == [claw_first_turn_authority.STATE_COMPLETED]
    assert_silent(caplog, log)


# --- 9. workspace_storage.create_approved_web_xlsx_workcopy --------------------------

PAYLOAD = b"synthetic-workbook-bytes"
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()


class _Bucket:
    def __init__(self, delete_error=None):
        self.delete_error = delete_error
        self.deleted = []

    async def put(self, key, payload, **kwargs):
        return None

    async def delete(self, key):
        self.deleted.append(key)
        if self.delete_error is not None:
            raise self.delete_error


def _workcopy(insert, bucket):
    store = workspace_storage.WorkspaceDocumentStore(
        SimpleNamespace(insert=insert), bucket)
    expires = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()

    async def metadata(**kwargs):
        return {"source_sha256": DIGEST, "original_immutable": True}

    async def loaded(**kwargs):
        return ({"source_sha256": DIGEST, "size_bytes": len(PAYLOAD),
                 "expires_at": expires, "filename": "synthetic.xlsx"}, PAYLOAD)

    store.get_web_xlsx_metadata = metadata
    store.get_web_xlsx = loaded
    return asyncio.run(store.create_approved_web_xlsx_workcopy(
        tenant_id="tenant_synthetic", owner_id="owner_synthetic",
        workspace_id="workspace_synthetic", source_document_id="doc_synthetic",
        expected_source_sha256=DIGEST, run_id="run_synthetic",
        grant_verifier=returns_value(True)))


def test_workcopy_cleanup_failure_logs_and_keeps_the_write_error(caplog):
    log = workspace_storage._LOG.name
    bucket = _Bucket(delete_error=RuntimeError(BODY))
    with caplog.at_level(logging.WARNING, logger=log):
        with pytest.raises(workspace_storage.WorkspaceStorageError):
            _workcopy(broken, bucket)
    assert len(bucket.deleted) == 1
    entry = only_entry(
        caplog, log, event="workspace_storage", stage="approved_workcopy_cleanup")
    assert entry["at"].endswith(":delete")


def test_workcopy_cleanup_success_and_normal_write_are_silent(caplog):
    log = workspace_storage._LOG.name
    bucket = _Bucket()
    with caplog.at_level(logging.WARNING, logger=log):
        with pytest.raises(workspace_storage.WorkspaceStorageError):
            _workcopy(broken, bucket)
        assert len(bucket.deleted) == 1
        written = _workcopy(returns(None), _Bucket())
    assert written["workcopy_sha256"] == DIGEST
    assert_silent(caplog, log)


# --- 10. b14_client.B14Client._record_ai_usage ---------------------------------------

def _record_usage(recorder):
    fake = SimpleNamespace(
        ai_usage_recorder=recorder, _ai_tier=returns_value("free"),
        _ai_work_type=returns_value("chat"))
    usage = SimpleNamespace(input_tokens=3, output_tokens=5)
    return asyncio.run(b14_client.B14Client._record_ai_usage(fake, None, None, usage))


def test_record_ai_usage_failure_logs_and_does_not_raise(caplog):
    log = b14_client._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        assert _record_usage(broken) is None
    entry = only_entry(caplog, log, event="b14_client", stage="record_ai_usage")
    assert entry["at"].endswith(":broken")


def test_record_ai_usage_success_is_silent(caplog):
    log = b14_client._LOG.name
    seen = []

    async def recorder(*args):
        seen.append(args)

    with caplog.at_level(logging.WARNING, logger=log):
        _record_usage(recorder)
    assert seen == [("free", "chat", 3, 5)]
    assert_silent(caplog, log)
