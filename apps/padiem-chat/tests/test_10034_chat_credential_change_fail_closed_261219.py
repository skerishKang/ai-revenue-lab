"""#10034: credential-change gates that must refuse instead of reporting success.

1. password_change: shared-session and external-credential revocations run
   before the password is stored; a failure answers 503 and leaves the password
   untouched. With nothing to revoke the change still succeeds.
2. password_reset_confirm: the same revocations run before the password and
   reset token are committed; a failure leaves both the password and the link
   retryable. With nothing to revoke the reset still succeeds.
3. password_login: a failed-attempt accounting exception is logged and refuses
   with 503 instead of returning a normal invalid-credentials answer; a normal
   failed attempt still counts without logging.
"""
from __future__ import annotations

import json
import logging

from app.auth import create_session_token
from _support.password_change import (
    CURRENT_PASSWORD,
    NEW_PASSWORD,
    build_app as build_change_app,
    call as change_call,
    seed_db as seed_change_db,
)
from _support.password_reset import (
    RecordingDelivery,
    _token_from_mail,
    build_app as build_reset_app,
    confirm_reset,
    request_reset,
    seed_db as seed_reset_db,
)
from app import auth_routes
from app import external_token_revoke
from app import password_failure_count
from app import shared_session_revoke

MARK = "fixture-message-must-not-leak"


def _records(caplog, logger):
    return [record for record in caplog.records if record.name == logger.name]


def _only_entry(caplog, logger, *, event, stage):
    records = _records(caplog, logger)
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    message = records[0].getMessage()
    assert MARK not in message
    entry = json.loads(message)
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert (entry["event"], entry["stage"], entry["exception"]) == (
        event, stage, "RuntimeError")
    assert entry["at"]
    return entry


def _password_hash(db, user_id):
    return db.conn.execute(
        "SELECT password_hash FROM password_credentials WHERE user_id=?",
        (user_id,),
    ).fetchone()[0]


def _failed_attempts(db, user_id):
    return db.conn.execute(
        "SELECT failed_attempts FROM password_credentials WHERE user_id=?",
        (user_id,),
    ).fetchone()[0]


# --- 1. password_change ------------------------------------------------------------


def _change_token(settings, user_id):
    return create_session_token(
        settings, user_id, canonical_session_id="authsession:b62:10034-change")


def _change_request(app, settings, token):
    return change_call(
        app,
        settings,
        "POST",
        "/api/auth/password/change",
        token=token,
        body={"current_password": CURRENT_PASSWORD, "new_password": NEW_PASSWORD},
    )


def test_password_change_shared_revoke_exception_refuses_and_logs(monkeypatch, caplog):
    events = []

    async def broken(request, user_id):
        events.append("shared")
        raise RuntimeError(MARK)

    async def external_ok(request, user_id):
        events.append("external")
        return True

    monkeypatch.setattr(shared_session_revoke, "revoke_after_credential_change", broken)
    monkeypatch.setattr(external_token_revoke, "revoke_after_credential_change", external_ok)
    db, ids = seed_change_db()
    before = _password_hash(db, ids["member"])
    app, settings, _authority = build_change_app(db)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        response = _change_request(app, settings, _change_token(settings, ids["member"]))
    assert response.status_code == 503
    body = response.json()
    assert body["error"]["code"] == "session_revocation_failed"
    assert "잠시 후 다시 시도" in body["error"]["message"]
    assert _password_hash(db, ids["member"]) == before
    assert events == ["shared"]
    _only_entry(
        caplog, auth_routes._LOG,
        event="auth_routes", stage="password_change_shared_session_revoke",
    )


def test_password_change_shared_revoke_false_refuses_without_warning(monkeypatch, caplog):
    async def failed(request, user_id):
        return False

    monkeypatch.setattr(shared_session_revoke, "revoke_after_credential_change", failed)
    db, ids = seed_change_db()
    before = _password_hash(db, ids["member"])
    app, settings, _authority = build_change_app(db)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        response = _change_request(app, settings, _change_token(settings, ids["member"]))
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "session_revocation_failed"
    assert _password_hash(db, ids["member"]) == before
    assert _records(caplog, auth_routes._LOG) == []


def test_password_change_external_revoke_exception_refuses_and_logs(monkeypatch, caplog):
    events = []

    async def shared_ok(request, user_id):
        events.append("shared")
        return True

    async def broken(request, user_id):
        events.append("external")
        raise RuntimeError(MARK)

    monkeypatch.setattr(shared_session_revoke, "revoke_after_credential_change", shared_ok)
    monkeypatch.setattr(external_token_revoke, "revoke_after_credential_change", broken)
    db, ids = seed_change_db()
    before = _password_hash(db, ids["member"])
    app, settings, _authority = build_change_app(db)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        response = _change_request(app, settings, _change_token(settings, ids["member"]))
    assert response.status_code == 503
    body = response.json()
    assert body["error"]["code"] == "session_revocation_failed"
    assert "잠시 후 다시 시도" in body["error"]["message"]
    assert _password_hash(db, ids["member"]) == before
    assert events == ["shared", "external"]
    _only_entry(
        caplog, auth_routes._LOG,
        event="auth_routes", stage="password_change_external_token_revoke",
    )


def test_password_change_external_revoke_false_refuses_without_warning(monkeypatch, caplog):
    async def shared_ok(request, user_id):
        return True

    async def failed(request, user_id):
        return False

    monkeypatch.setattr(shared_session_revoke, "revoke_after_credential_change", shared_ok)
    monkeypatch.setattr(external_token_revoke, "revoke_after_credential_change", failed)
    db, ids = seed_change_db()
    before = _password_hash(db, ids["member"])
    app, settings, _authority = build_change_app(db)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        response = _change_request(app, settings, _change_token(settings, ids["member"]))
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "session_revocation_failed"
    assert _password_hash(db, ids["member"]) == before
    assert _records(caplog, auth_routes._LOG) == []


def test_password_change_with_nothing_to_revoke_still_changes_password(caplog):
    db, ids = seed_change_db()
    before = _password_hash(db, ids["member"])
    app, settings, _authority = build_change_app(db)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        response = _change_request(app, settings, _change_token(settings, ids["member"]))
    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert _password_hash(db, ids["member"]) != before
    assert _records(caplog, auth_routes._LOG) == []


# --- 2. password_reset_confirm -----------------------------------------------------


def _reset_state():
    db, ids = seed_reset_db()
    delivery = RecordingDelivery()
    app, settings = build_reset_app(db, delivery=delivery)
    request_reset(app, ids["member_email"])
    token = _token_from_mail(delivery)
    return app, settings, db, ids, token


def test_password_reset_confirm_shared_revoke_exception_refuses_and_retries(
    monkeypatch, caplog
):
    app, _settings, db, ids, token = _reset_state()
    before = _password_hash(db, ids["member"])

    async def broken(request, user_id):
        raise RuntimeError(MARK)

    async def ok(request, user_id):
        return True

    monkeypatch.setattr(shared_session_revoke, "revoke_after_credential_change", broken)
    monkeypatch.setattr(external_token_revoke, "revoke_after_credential_change", ok)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        response = confirm_reset(app, token)
    assert response.status_code == 503
    body = response.json()
    assert body["error"]["code"] == "session_revocation_failed"
    assert "잠시 후 다시 시도" in body["error"]["message"]
    assert _password_hash(db, ids["member"]) == before
    _only_entry(
        caplog, auth_routes._LOG,
        event="auth_routes", stage="password_reset_confirm_shared_session_revoke",
    )

    # The same reset link is still open and completes once revocation succeeds.
    monkeypatch.setattr(shared_session_revoke, "revoke_after_credential_change", ok)
    retried = confirm_reset(app, token)
    assert retried.status_code == 200
    assert _password_hash(db, ids["member"]) != before


def test_password_reset_confirm_shared_revoke_false_refuses_without_warning(
    monkeypatch, caplog
):
    app, _settings, db, ids, token = _reset_state()
    before = _password_hash(db, ids["member"])

    async def failed(request, user_id):
        return False

    async def ok(request, user_id):
        return True

    monkeypatch.setattr(shared_session_revoke, "revoke_after_credential_change", failed)
    monkeypatch.setattr(external_token_revoke, "revoke_after_credential_change", ok)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        response = confirm_reset(app, token)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "session_revocation_failed"
    assert _password_hash(db, ids["member"]) == before
    assert _records(caplog, auth_routes._LOG) == []


def test_password_reset_confirm_external_revoke_exception_refuses_and_retries(
    monkeypatch, caplog
):
    app, _settings, db, ids, token = _reset_state()
    before = _password_hash(db, ids["member"])

    async def ok(request, user_id):
        return True

    async def broken(request, user_id):
        raise RuntimeError(MARK)

    monkeypatch.setattr(shared_session_revoke, "revoke_after_credential_change", ok)
    monkeypatch.setattr(external_token_revoke, "revoke_after_credential_change", broken)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        response = confirm_reset(app, token)
    assert response.status_code == 503
    body = response.json()
    assert body["error"]["code"] == "session_revocation_failed"
    assert "잠시 후 다시 시도" in body["error"]["message"]
    assert _password_hash(db, ids["member"]) == before
    _only_entry(
        caplog, auth_routes._LOG,
        event="auth_routes", stage="password_reset_confirm_external_token_revoke",
    )

    monkeypatch.setattr(external_token_revoke, "revoke_after_credential_change", ok)
    retried = confirm_reset(app, token)
    assert retried.status_code == 200
    assert _password_hash(db, ids["member"]) != before


def test_password_reset_confirm_external_revoke_false_refuses_without_warning(
    monkeypatch, caplog
):
    app, _settings, db, ids, token = _reset_state()
    before = _password_hash(db, ids["member"])

    async def ok(request, user_id):
        return True

    async def failed(request, user_id):
        return False

    monkeypatch.setattr(shared_session_revoke, "revoke_after_credential_change", ok)
    monkeypatch.setattr(external_token_revoke, "revoke_after_credential_change", failed)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        response = confirm_reset(app, token)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "session_revocation_failed"
    assert _password_hash(db, ids["member"]) == before
    assert _records(caplog, auth_routes._LOG) == []


def test_password_reset_confirm_with_nothing_to_revoke_still_succeeds(caplog):
    app, _settings, db, ids, token = _reset_state()
    before = _password_hash(db, ids["member"])
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        response = confirm_reset(app, token)
    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert _password_hash(db, ids["member"]) != before
    assert _records(caplog, auth_routes._LOG) == []


# --- 3. password_login failed-attempt accounting ----------------------------------


def _wrong_login(app, settings, email):
    return change_call(
        app,
        settings,
        "POST",
        "/api/auth/password/login",
        body={"identifier": email, "password": "wrong-fixture-value"},
    )


def test_password_login_failure_record_exception_refuses_and_logs(monkeypatch, caplog):
    async def broken(*args, **kwargs):
        raise RuntimeError(MARK)

    monkeypatch.setattr(
        password_failure_count, "record_failed_password_attempt", broken)
    db, ids = seed_change_db()
    app, settings, _authority = build_change_app(db)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        response = _wrong_login(app, settings, ids["member_email"])
    assert response.status_code == 503
    body = response.json()
    assert body["error"]["code"] == "auth_storage_error"
    assert "잠시 후 다시 시도" in body["error"]["message"]
    assert _failed_attempts(db, ids["member"]) == 0
    _only_entry(
        caplog, auth_routes._LOG,
        event="auth_routes", stage="password_login_failure_record",
    )


def test_password_login_failure_record_normal_path_stays_401_without_warning(caplog):
    db, ids = seed_change_db()
    app, settings, _authority = build_change_app(db)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        response = _wrong_login(app, settings, ids["member_email"])
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_credentials"
    assert _failed_attempts(db, ids["member"]) == 1
    assert _records(caplog, auth_routes._LOG) == []
