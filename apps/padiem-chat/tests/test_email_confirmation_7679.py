"""Optional email confirmation (#7679): Chat's signed mail port.

Chat only sends the mail. The signed route, a fake delivery and the real
migration SQLite show that nothing is stored and the token stays in the mail.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re

import httpx
import pytest

from app.config import Settings
from app.email_confirmation import (EMAIL_CONFIRMATION_PATH, PERSONA_KEY_STATUS_PATH,
                                    confirmation_token_digest)
from _support.email_recovery import BASE, EMAIL, SECRET, build
from _support.password_rpc import proof_headers

ACCOUNT_ID = "usr_" + "a" * 32


def payload(*, lang="ko", account_id=ACCOUNT_ID):
    return {"email": EMAIL, "lang": lang, "product_user_id": account_id}


def build_confirm(*, enabled=True):
    app, db, mail = build(enabled=False)  # independent of the recovery switch
    object.__setattr__(app.state.settings, "email_confirmation_enabled", enabled)
    return app, db, mail


def send(app, payload, *, secret=SECRET, headers=None, method="POST"):
    body = json.dumps(payload, separators=(",", ":")).encode()
    signed = proof_headers(secret, EMAIL_CONFIRMATION_PATH, body) if headers is None else headers

    async def call():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as client:
            return await client.request(method, EMAIL_CONFIRMATION_PATH, content=body, headers=signed)

    return asyncio.run(call())


def snapshot(db):
    names = [name for (name,) in db.connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name<>'password_rpc_service_ids'")]
    return {name: db.connection.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0] for name in names}


def add_account(db, *, ai_tester=1, admin=False):
    db.connection.execute(
        "INSERT INTO users (id,auth_provider,provider_subject,email,display_name,picture_url,"
        "created_at,updated_at,ai_tester) VALUES (?,'google',?,'fixture@example.test','','','','',?)",
        (ACCOUNT_ID, ACCOUNT_ID, ai_tester))
    if admin:
        db.connection.execute(
            "INSERT INTO platform_admin_roles (user_id,role,granted_by,created_at,updated_at) "
            "VALUES (?,'ADMIN',?,'','')", (ACCOUNT_ID, "usr_" + "b" * 32))


def add_persona_key(db, *, revoked=False):
    db.connection.execute(
        "INSERT INTO persona_keys (id,user_id,key_hash,created_by,created_at,revoked_at) "
        "VALUES (?,?,?,?,?,?)",
        ("pkey_" + "c" * 32, ACCOUNT_ID, "d" * 64, "fixture", "2026-01-01T00:00:00Z",
         "2026-01-02T00:00:00Z" if revoked else None))


def add_password_epoch(db):
    db.connection.execute(
        "INSERT INTO password_credentials "
        "(user_id,username,password_hash,failed_attempts,locked_until,created_at,updated_at) "
        "VALUES (?,'fixture@example.test','not-a-verifiable-fixture',0,NULL,?,?)",
        (ACCOUNT_ID, "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"))


def key_status(app, *, secret=SECRET, headers=None, account_id=ACCOUNT_ID):
    body = json.dumps({'product_user_id': account_id}, separators=(',', ':')).encode()
    signed = proof_headers(secret, PERSONA_KEY_STATUS_PATH, body) if headers is None else headers

    async def call():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as client:
            return await client.post(PERSONA_KEY_STATUS_PATH, content=body, headers=signed)

    return asyncio.run(call())


def test_one_mail_with_the_link_and_only_its_digest_in_the_answer():
    app, db, mail = build_confirm()
    assert app.state.persona_key_store is not None, "build binds the real persona key authority"
    add_account(db, ai_tester=0)
    before = snapshot(db)
    answer = send(app, payload())
    assert answer.status_code == 200
    (message,) = mail.messages
    assert message["to"] == EMAIL and message["subject"] == "[PADIEM] 이메일 확인"
    token = re.search(r"https://auth\.padiem\.net/email/confirm#token=([A-Za-z0-9_-]{43})\s", message["text"]).group(1)
    assert "누르지 않아도 계정은 그대로 쓸 수 있습니다" in message["text"]
    assert answer.json() == {"ok": True, "token_digest": confirmation_token_digest(token)}
    assert re.fullmatch(r"[0-9a-f]{64}", answer.json()["token_digest"])
    assert token not in answer.text
    assert snapshot(db) == before, "Chat keeps no row for a confirmation mail"


def test_chat_and_the_auth_worker_compute_the_same_digest_for_a_link():
    # The same constant is pinned in apps/padiem-auth/test/email-confirmation.test.mjs.
    assert confirmation_token_digest("t" * 43) == "afe9bf3d6c203d28561b28b427cdd6abc285ab1c5b8158a7212e6336644b6d80"


@pytest.mark.parametrize("revoked", [False, True])
def test_ai_customer_with_a_live_or_revoked_persona_key_is_not_mailed(revoked):
    app, db, mail = build_confirm()
    add_account(db)
    add_persona_key(db, revoked=revoked)
    answer = send(app, payload())
    assert (answer.status_code, answer.json()) == (200, {"ok": False})
    assert mail.messages == []


def test_admin_is_not_excluded_even_with_an_ai_customer_flag_and_a_persona_key():
    app, db, mail = build_confirm()
    add_account(db, admin=True)
    add_persona_key(db)
    answer = send(app, payload())
    assert answer.status_code == 200 and answer.json()["ok"] is True
    assert len(mail.messages) == 1


def test_english_mail_and_a_fresh_token_each_time():
    app, _, mail = build_confirm()
    first = send(app, payload(lang="en")).json()
    second = send(app, payload(lang="en")).json()
    assert mail.messages[0]["subject"] == "[PADIEM] Confirm your email"
    assert "Your account keeps working even if you do not." in mail.messages[0]["text"]
    assert first["token_digest"] != second["token_digest"]


@pytest.mark.parametrize("result", [False, RuntimeError("synthetic"), None])
def test_a_mail_that_was_not_sent_is_reported_and_names_no_digest(result, caplog):
    app, _, mail = build_confirm()
    if result is None:
        app.state.password_reset_delivery = None
    else:
        mail.result = result
    with caplog.at_level(logging.WARNING):
        answer = send(app, payload())
    assert (answer.status_code, answer.json()) == (200, {"ok": False})
    lines = [r.getMessage() for r in caplog.records if r.name.endswith("email_confirmation")]
    assert lines == ["email_confirmation reason=" + ("delivery_unconfigured" if result is None else "delivery_failed")]
    assert EMAIL not in " ".join(lines)


@pytest.mark.parametrize(("store_failure", "reason"), [
    (None, "persona_key_store_unavailable"),
    (RuntimeError("synthetic"), "persona_key_check_failed"),
])
def test_persona_key_lookup_failure_closes_the_mail_path(store_failure, reason, caplog):
    class BrokenStore:
        async def has_key_for_ai_customer(self, _account_id):
            raise store_failure

    app, _, mail = build_confirm()
    if store_failure is not None:
        app.state.persona_key_store = BrokenStore()
    else:
        app.state.persona_key_store = None
    with caplog.at_level(logging.WARNING):
        answer = send(app, payload())
    assert (answer.status_code, answer.json()) == (200, {"ok": False})
    assert mail.messages == []
    lines = [r.getMessage() for r in caplog.records if r.name.endswith("email_confirmation")]
    assert lines == ["email_confirmation reason=" + reason]
    assert ACCOUNT_ID not in " ".join(lines) and EMAIL not in " ".join(lines)


def test_the_token_and_the_address_never_reach_a_log_line(caplog):
    app, _, mail = build_confirm()
    with caplog.at_level(logging.DEBUG):
        send(app, payload())
    token = mail.messages[0]["text"].split("#token=", 1)[1].split()[0]
    assert all(token not in record.getMessage() and EMAIL not in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize("request_payload", [
    {"email": EMAIL}, payload(lang="fr"),
    {"email": "not-an-address", "lang": "ko", "product_user_id": ACCOUNT_ID},
    payload() | {"token": "x"}, ["list"],
    payload(account_id="sub_existing_account_7606"),
    payload(account_id="usr_" + "A" * 32),
    payload(account_id="usr_" + "a" * 31),
    payload(account_id=None),
])
def test_a_malformed_request_sends_nothing(request_payload):
    app, _, mail = build_confirm()
    assert send(app, request_payload).status_code == 400
    assert mail.messages == []


def test_unsigned_wrong_secret_and_replayed_calls_are_refused():
    app, _, mail = build_confirm()
    request_payload = payload()
    body = json.dumps(request_payload, separators=(",", ":")).encode()
    assert send(app, request_payload, headers={"content-type": "application/json"}).status_code == 401
    assert send(app, request_payload, secret="another-secret-that-is-long-enough-000").status_code == 401
    signed = proof_headers(SECRET, EMAIL_CONFIRMATION_PATH, body)
    assert send(app, request_payload, headers=signed).status_code == 200
    assert send(app, request_payload, headers=signed).status_code == 409
    assert len(mail.messages) == 1


@pytest.mark.parametrize("method", ["GET", "POST", "PUT", "DELETE"])
def test_switch_off_the_route_does_not_exist_and_no_mail_or_replay_row_is_written(method):
    app, db, mail = build_confirm(enabled=False)
    assert send(app, payload(), method=method).status_code == 404
    assert mail.messages == []
    assert db.connection.execute("SELECT COUNT(*) FROM password_rpc_service_ids").fetchone()[0] == 0


@pytest.mark.parametrize('enabled', [False, True])
def test_persona_status_rechecks_a_live_non_admin_key_in_both_switch_phases(enabled):
    app, db, mail = build_confirm(enabled=enabled)
    add_account(db)
    add_password_epoch(db)
    add_persona_key(db)
    answer = key_status(app)
    assert (answer.status_code, answer.json()) == (200, {
        'ok': True, 'email': 'fixture@example.test',
        'credential_epoch': '2026-01-01T00:00:00+00:00'})
    assert mail.messages == []


@pytest.mark.parametrize(('admin', 'revoked', 'with_key'), [
    (False, False, False), (False, True, True), (True, False, True),
])
def test_persona_status_refuses_missing_revoked_or_admin_keyholders(admin, revoked, with_key):
    app, db, mail = build_confirm(enabled=False)
    add_account(db, admin=admin)
    add_password_epoch(db)
    if with_key:
        add_persona_key(db, revoked=revoked)
    answer = key_status(app)
    assert answer.status_code == 403
    assert answer.json()['error']['code'] == 'persona_key_account_not_ai_customer'
    assert mail.messages == []


def test_persona_status_rejects_bad_proofs_body_substitution_and_replay():
    app, db, _ = build_confirm(enabled=False)
    add_account(db)
    add_password_epoch(db)
    add_persona_key(db)
    body = json.dumps({'product_user_id': ACCOUNT_ID}, separators=(',', ':')).encode()
    signed = proof_headers(SECRET, PERSONA_KEY_STATUS_PATH, body)
    assert key_status(app, secret='another-secret-that-is-long-enough-000').status_code == 401
    assert key_status(app, headers={'content-type': 'application/json'}).status_code == 401
    substituted = proof_headers(SECRET, EMAIL_CONFIRMATION_PATH, body)
    assert key_status(app, headers=substituted).status_code == 401
    assert key_status(app, headers=signed).status_code == 200
    assert key_status(app, headers=signed).status_code == 409
    other_body = json.dumps({'product_user_id': 'usr_' + 'b' * 32}, separators=(',', ':')).encode()

    async def substituted_body():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as client:
            return await client.post(PERSONA_KEY_STATUS_PATH, content=other_body, headers=signed)

    assert asyncio.run(substituted_body()).status_code == 401


def test_persona_status_refuses_an_ordinary_account_even_with_a_live_key_row():
    app, db, mail = build_confirm(enabled=False)
    add_account(db, ai_tester=0)
    add_password_epoch(db)
    add_persona_key(db)
    answer = key_status(app)
    assert (answer.status_code, answer.json()) == (403, {
        'error': {'code': 'persona_key_account_not_ai_customer',
                  'message': 'persona key account refused'}})
    assert mail.messages == []


def test_persona_status_store_failure_does_not_claim_customer_status():
    class BrokenKeys:
        async def live_persona_key_identity(self, _account_id):
            raise RuntimeError('synthetic')

    app, db, _ = build_confirm(enabled=False)
    add_account(db)
    add_password_epoch(db)
    add_persona_key(db)
    app.state.persona_key_store = BrokenKeys()
    answer = key_status(app)
    assert answer.status_code == 503
    assert answer.json()['error']['code'] == 'persona_key_status_unavailable'


def test_switch_defaults_off_and_is_read_from_the_host_and_the_worker(monkeypatch):
    from app.worker_config import settings_from_worker_bindings
    monkeypatch.delenv("PADIEM_AUTH_EMAIL_CONFIRMATION_ENABLED", raising=False)
    assert Settings.from_env().email_confirmation_enabled is False
    monkeypatch.setenv("PADIEM_AUTH_EMAIL_CONFIRMATION_ENABLED", "true")
    assert Settings.from_env().email_confirmation_enabled is True
    assert Settings.from_values(email_confirmation_enabled="false").email_confirmation_enabled is False
    assert settings_from_worker_bindings({}).email_confirmation_enabled is False
    assert settings_from_worker_bindings(
        {"PADIEM_AUTH_EMAIL_CONFIRMATION_ENABLED": "true"}).email_confirmation_enabled is True
