"""#10034: three Chat gates whose swallowed error used to let the request through.

1. Shadow denylist lookup: an exception now answers denied instead of absent.
2. Password login: pending credential-change revocations are flushed before a
   session is issued; a failed flush answers 503 and issues no cookie. When
   there is nothing to revoke, the login passes through as before.
3. MCP account switch: a canonical session revocation failure answers 503 and
   the consent screen shows the switch failure instead of navigating as success.

Every site logs one warning with kind and place only, and stays silent on the
normal path.
"""
from __future__ import annotations

import asyncio
import json
import logging
import secrets
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from starlette.requests import Request

from app import auth_routes
from app import auth_shadow_verify
from app import external_token_revoke
from app import mcp_oauth
from app import shared_session_revoke
from app.config import Settings
import locale_bundle
from _support.claw_static import sheet

MARK = "fixture-message-must-not-leak"
USER = "usr_" + "a" * 32
EMAIL = "fixture-user@example.test"
AUTHORIZE_TARGET = "/oauth/authorize?state=fixture-state"
BASE = "https://chat.example.test"


def _records(caplog, logger):
    return [record for record in caplog.records if record.name == logger.name]


def _only_entry(caplog, logger, *, event, stage, exception="RuntimeError"):
    records = _records(caplog, logger)
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    message = records[0].getMessage()
    assert MARK not in message
    entry = json.loads(message)
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert (entry["event"], entry["stage"], entry["exception"]) == (event, stage, exception)
    assert entry["at"]
    return entry


def _json(response):
    return json.loads(response.body)


def _set_cookie(response):
    return " ".join(
        value.decode("latin-1") for name, value in response.raw_headers
        if name.lower() == b"set-cookie"
    )


def _settings():
    return Settings.from_values(
        runtime_mode="mock",
        auth_mode="password",
        public_base_url=BASE,
        session_secret=secrets.token_urlsafe(32),
        session_max_age_seconds=3600,
    )


@pytest.fixture(autouse=True)
def _clean_denylist():
    auth_shadow_verify.clear_denylist_for_tests()
    yield
    auth_shadow_verify.clear_denylist_for_tests()


# --- 1. auth_shadow_verify.is_denylisted ------------------------------------------


def test_denylist_lookup_error_fails_closed_and_logs(monkeypatch, caplog):
    def broken_clock():
        raise RuntimeError(MARK)

    monkeypatch.setattr(auth_shadow_verify, "_denylist_clock", broken_clock)
    with caplog.at_level(logging.WARNING, logger=auth_shadow_verify._LOG.name):
        assert auth_shadow_verify.is_denylisted("fixture-sid", "fixture-account") is True
    _only_entry(
        caplog, auth_shadow_verify._LOG,
        event="auth_shadow_verify", stage="is_denylisted",
    )


def test_denylist_lookup_normal_path_stays_silent(caplog):
    with caplog.at_level(logging.WARNING, logger=auth_shadow_verify._LOG.name):
        assert auth_shadow_verify.is_denylisted("fixture-sid", "fixture-account") is False
        auth_shadow_verify.record_denylist("fixture-sid", "fixture-account")
        assert auth_shadow_verify.is_denylisted("fixture-sid", "fixture-account") is True
    assert _records(caplog, auth_shadow_verify._LOG) == []


# --- 2. auth_routes.password_login: flush pending revocations before issuance --------


class _NoPendingDb:
    """A D1 binding whose pending-revocation SELECT finds no row."""

    def prepare(self, sql):
        assert "_pending" in sql
        return self

    def bind(self, *args):
        return self

    async def first(self):
        return None


class _PasswordStore:
    def __init__(self):
        self.reset_calls = []

    async def find_password_credential(self, identifier):
        assert identifier == EMAIL
        profile = SimpleNamespace(
            id=USER,
            email=EMAIL,
            username=EMAIL,
            public_dict=lambda: {"id": USER, "email": EMAIL},
        )
        return SimpleNamespace(
            user=profile,
            username=EMAIL,
            password_hash="fixture-stored-hash",
            failed_attempts=0,
            locked_until=None,
        )

    async def reset_password_failures(self, user_id):
        self.reset_calls.append(user_id)


def _password_request(store, *, account_data_db=None):
    state = SimpleNamespace(
        settings=_settings(),
        history_store=store,
        account_data_db=account_data_db,
        control_plane_identity_authority=None,
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


def _prepare_password_login(monkeypatch, *, account_data_db=None):
    events = []
    store = _PasswordStore()

    async def body(request):
        return {"identifier": EMAIL, "password": "fixture-value"}

    async def verify(password, stored_hash):
        return True

    async def bind(*args, **kwargs):
        events.append("bind")
        return None

    monkeypatch.setattr(auth_routes, "_email_login_moved", lambda request: None)
    monkeypatch.setattr(auth_routes, "password_auth_ready", lambda request: True)
    monkeypatch.setattr(auth_routes, "_json_body", body)
    monkeypatch.setattr(auth_routes, "verify_password_async", verify)
    monkeypatch.setattr(auth_routes, "bind_after_verified_login", bind)
    request = _password_request(store, account_data_db=account_data_db)
    return request, events, store


def _assert_refused_login(response, events, *, expected_events):
    assert response.status_code == 503
    assert _json(response)["error"]["code"] == "auth_storage_error"
    assert not any(name == b"set-cookie" for name, _value in response.raw_headers)
    assert events == expected_events


def test_password_login_shared_revoke_exception_refuses_and_logs(monkeypatch, caplog):
    request, events, _store = _prepare_password_login(monkeypatch)

    async def broken(request, user_id):
        events.append("flush_shared")
        assert user_id == USER
        raise RuntimeError(MARK)

    async def external_ok(request, user_id):
        events.append("flush_external")
        return True

    monkeypatch.setattr(shared_session_revoke, "flush_pending", broken)
    monkeypatch.setattr(external_token_revoke, "flush_pending", external_ok)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        response = asyncio.run(auth_routes.password_login(request))
    _assert_refused_login(response, events, expected_events=["flush_shared"])
    _only_entry(
        caplog, auth_routes._LOG,
        event="auth_routes",
        stage="password_login_shared_session_revoke_flush",
    )


def test_password_login_shared_revoke_false_refuses_without_warning(monkeypatch, caplog):
    request, events, _store = _prepare_password_login(monkeypatch)

    async def failed(request, user_id):
        events.append("flush_shared")
        return False

    async def external_ok(request, user_id):
        events.append("flush_external")
        return True

    monkeypatch.setattr(shared_session_revoke, "flush_pending", failed)
    monkeypatch.setattr(external_token_revoke, "flush_pending", external_ok)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        response = asyncio.run(auth_routes.password_login(request))
    _assert_refused_login(response, events, expected_events=["flush_shared"])
    assert _records(caplog, auth_routes._LOG) == []


def test_password_login_external_revoke_exception_refuses_and_logs(monkeypatch, caplog):
    request, events, _store = _prepare_password_login(monkeypatch)

    async def shared_ok(request, user_id):
        events.append("flush_shared")
        return True

    async def broken(request, user_id):
        events.append("flush_external")
        assert user_id == USER
        raise RuntimeError(MARK)

    monkeypatch.setattr(shared_session_revoke, "flush_pending", shared_ok)
    monkeypatch.setattr(external_token_revoke, "flush_pending", broken)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        response = asyncio.run(auth_routes.password_login(request))
    _assert_refused_login(
        response, events, expected_events=["flush_shared", "flush_external"])
    _only_entry(
        caplog, auth_routes._LOG,
        event="auth_routes",
        stage="password_login_external_token_revoke_flush",
    )


def test_password_login_external_revoke_false_refuses_without_warning(monkeypatch, caplog):
    request, events, _store = _prepare_password_login(monkeypatch)

    async def shared_ok(request, user_id):
        events.append("flush_shared")
        return True

    async def failed(request, user_id):
        events.append("flush_external")
        return False

    monkeypatch.setattr(shared_session_revoke, "flush_pending", shared_ok)
    monkeypatch.setattr(external_token_revoke, "flush_pending", failed)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        response = asyncio.run(auth_routes.password_login(request))
    _assert_refused_login(
        response, events, expected_events=["flush_shared", "flush_external"])
    assert _records(caplog, auth_routes._LOG) == []


def test_password_login_with_nothing_to_revoke_passes_through_silently(monkeypatch, caplog):
    # Real shared_session_revoke/external_token_revoke flush_pending run against
    # a store that has no pending row: both return True and login succeeds.
    request, events, store = _prepare_password_login(
        monkeypatch, account_data_db=_NoPendingDb())
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        response = asyncio.run(auth_routes.password_login(request))
    assert response.status_code == 200
    assert _json(response)["ok"] is True
    assert any(name == b"set-cookie" for name, _value in response.raw_headers)
    assert events == ["bind"]
    assert store.reset_calls == [USER]
    assert _records(caplog, auth_routes._LOG) == []


# --- 3. mcp_oauth.switch_account + consent screen -----------------------------------


def _switch_request(*, authority=None):
    query = urlencode({"next": AUTHORIZE_TARGET}).encode()
    headers = [
        (b"origin", BASE.encode()),
        (b"cookie", b"padiem_session=fixture-cookie"),
    ]
    app = SimpleNamespace(state=SimpleNamespace(
        settings=_settings(),
        control_plane_identity_authority=authority,
    ))
    return Request({
        "type": "http",
        "method": "POST",
        "path": mcp_oauth.SWITCH_ACCOUNT_PATH,
        "query_string": query,
        "headers": headers,
        "app": app,
    })


def test_switch_account_revoke_exception_answers_503_and_logs(monkeypatch, caplog):
    async def broken(request, *, confirm_generation=False):
        raise RuntimeError(MARK)

    monkeypatch.setattr(auth_routes, "_revoke_canonical_session", broken)
    with caplog.at_level(logging.WARNING, logger=mcp_oauth._LOG.name):
        response = asyncio.run(mcp_oauth.switch_account(_switch_request()))
    assert response.status_code == 503
    assert "location" not in {name.lower() for name in response.headers}
    body = _json(response)
    assert body["error"]["code"] == "session_revocation_failed"
    assert body["error"]["retryable"] is True
    assert "Max-Age=0" in _set_cookie(response)
    _only_entry(
        caplog, mcp_oauth._LOG,
        event="mcp_oauth", stage="switch_account_revoke",
    )


def test_switch_account_revoke_reported_failure_answers_503_without_warning(monkeypatch, caplog):
    async def failed(request, *, confirm_generation=False):
        return "session_revocation_failed"

    monkeypatch.setattr(auth_routes, "_revoke_canonical_session", failed)
    with caplog.at_level(logging.WARNING, logger=mcp_oauth._LOG.name):
        response = asyncio.run(mcp_oauth.switch_account(_switch_request()))
    assert response.status_code == 503
    assert _json(response)["error"]["code"] == "session_revocation_failed"
    assert _records(caplog, mcp_oauth._LOG) == []


def test_switch_account_normal_still_redirects_and_clears_cookies(monkeypatch, caplog):
    calls = []

    async def revoked(request, *, confirm_generation=False):
        calls.append(confirm_generation)
        return None

    monkeypatch.setattr(auth_routes, "_revoke_canonical_session", revoked)
    with caplog.at_level(logging.WARNING, logger=mcp_oauth._LOG.name):
        response = asyncio.run(mcp_oauth.switch_account(_switch_request()))
    assert response.status_code == 302
    assert response.headers["location"] == AUTHORIZE_TARGET
    assert calls == [True]
    assert "Max-Age=0" in _set_cookie(response)
    assert _records(caplog, mcp_oauth._LOG) == []


def test_switch_account_without_authority_still_passes_through(monkeypatch):
    # A deployment without a canonical authority has nothing to revoke:
    # "session_revocation_unavailable" is not a failed sign-out there.
    async def unavailable(request, *, confirm_generation=False):
        return "session_revocation_unavailable"

    monkeypatch.setattr(auth_routes, "_revoke_canonical_session", unavailable)
    response = asyncio.run(mcp_oauth.switch_account(_switch_request()))
    assert response.status_code == 302
    assert response.headers["location"] == AUTHORIZE_TARGET


def test_consent_script_surfaces_switch_failure_and_copy_exists_in_both_locales():
    consent = sheet("mcp-oauth-consent.js")
    switch = consent.split("function submitSwitchAccount", 1)[1].split(
        "function showLogin", 1)[0]
    assert "showStatus(\"mcp-oauth-switch-failed\")" in switch
    assert "response.ok" in switch
    assert "window.location.assign(next)" in switch
    ko = locale_bundle.keys("ko")
    en = locale_bundle.keys("en")
    assert "mcp-oauth-switch-failed" in ko and "mcp-oauth-switch-failed" in en
    assert ko["mcp-oauth-switch-failed"] != en["mcp-oauth-switch-failed"]
    assert '"mcp-oauth-switch-failed":' in sheet("locale-pc-connect.js")
