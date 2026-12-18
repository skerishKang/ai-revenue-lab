"""#10034 fail-closed checks: a swallowed failure must not pass the gate.

Three sites whose exceptions used to let the request continue are covered:
the PC presence read before asking for a helper report, the external
credential revocation before a password-find credential change commits, and
the pending shared-session revocation retry on common login/refresh.
"""
from __future__ import annotations

import asyncio
import json
import logging
import secrets
from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlparse

from starlette.requests import Request
from starlette.responses import RedirectResponse

from app import auth_routes
from app import external_token_revoke
from app import password_recovery
from app import pc_helper_evidence
from app import shared_session_revoke
from app.password_auth import PasswordAuthError, validate_password
from app.shared_login_flow import REFRESH_COOKIE, SharedLoginFlow

SECRET = "synthetic-private-exception-message-not-logged"
PC = "node//synthetic-pc-one"
USER = "usr_" + "a" * 32
EMAIL = "returning@example.test"
ACCOUNT = "sub_synthetic_recovery_account"
EPOCH = "2026-10-01T10:00:00+00:00"


def _records(caplog, logger):
    return [record for record in caplog.records if record.name == logger.name]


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


def _new_password(identifier):
    while True:
        candidate = "pw-" + secrets.token_urlsafe(24)
        try:
            return validate_password(candidate, identifier=identifier)
        except PasswordAuthError:
            continue


# --- 1. pc_helper_evidence: presence read failure is not connected ----------------------


def test_presence_load_failure_blocks_the_helper_ask_and_logs(caplog):
    asked = []

    class Drive:
        async def load_helper_ready(self, **kwargs):
            return None

        async def request_helper_refresh(self, **kwargs):
            asked.append(kwargs["device_id"])
            return "asked"

    async def broken(device_id):
        raise RuntimeError(SECRET)

    state = SimpleNamespace(
        mesh_device_presence_store=SimpleNamespace(load=broken),
        mesh_device_drive_store=Drive(),
    )
    assert asyncio.run(pc_helper_evidence._connected(state, PC)) is False
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=pc_helper_evidence._LOG.name):
        assert asyncio.run(pc_helper_evidence.ensure_helper_report(state, PC, wait=False)) is False
    assert asked == []
    _only_entry(
        caplog, pc_helper_evidence._LOG,
        event="pc_helper_evidence", stage="connected", exception="RuntimeError",
    )


def test_connected_presence_row_still_allows_the_helper_ask(caplog):
    asked = []

    class Drive:
        async def load_helper_ready(self, **kwargs):
            return None

        async def request_helper_refresh(self, **kwargs):
            asked.append(kwargs["device_id"])
            return "fresh"

    async def load(device_id):
        return {
            "device_id": device_id,
            "source": "mesh",
            "connected": True,
            "received_at": datetime.now(timezone.utc).isoformat(),
        }

    state = SimpleNamespace(
        mesh_device_presence_store=SimpleNamespace(load=load),
        mesh_device_drive_store=Drive(),
    )
    with caplog.at_level(logging.WARNING, logger=pc_helper_evidence._LOG.name):
        assert asyncio.run(pc_helper_evidence.ensure_helper_report(state, PC, wait=False)) is True
    assert asked == [PC]
    assert _records(caplog, pc_helper_evidence._LOG) == []


# --- 2. password_recovery: external revocation failure stops the reset ------------------


class _Statement:
    def bind(self, *args):
        return self


class _ResetDb:
    def __init__(self, events):
        self.events = events
        self.batch_calls = 0

    def prepare(self, sql):
        return _Statement()

    async def batch(self, statements):
        self.batch_calls += 1
        self.events.append("password_batch")
        return [SimpleNamespace(results=[{"user_id": USER}], meta={"changes": 1})]


def _reset_request():
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        password_recovery_clock=lambda: 1700000000,
        settings=SimpleNamespace(),
    )))


def _reset_row():
    return {
        "email": EMAIL,
        "user_id": USER,
        "account_id": ACCOUNT,
        "credential_epoch": EPOCH,
    }


def _run_reset(monkeypatch, events, revoke):
    async def end_sessions(request, **kwargs):
        events.append("end_sessions")
        return None

    monkeypatch.setattr(auth_routes, "end_sessions_for_credential_reset", end_sessions)
    monkeypatch.setattr(external_token_revoke, "revoke_after_credential_change", revoke)
    db = _ResetDb(events)
    request = _reset_request()
    password = _new_password(EMAIL)
    payload = {"token": "synthetic-mail-proof", "new_password": password}
    return asyncio.run(password_recovery._complete_reset(
        request, db, secrets.token_urlsafe(16), payload, _reset_row())), db


def test_complete_reset_external_revoke_exception_fails_before_password_update(monkeypatch, caplog):
    events = []

    async def broken(request, user_id):
        events.append("external_revoke")
        raise RuntimeError(SECRET)

    with caplog.at_level(logging.WARNING, logger=password_recovery._LOG.name):
        response, db = _run_reset(monkeypatch, events, broken)
    assert response.status_code == 503
    assert json.loads(response.body)["error"]["code"] == "password_recovery_unavailable"
    assert events == ["end_sessions", "external_revoke"]
    assert db.batch_calls == 0
    _only_entry(
        caplog, password_recovery._LOG,
        event="password_recovery", stage="complete_reset_external_token_revoke",
        exception="RuntimeError",
    )


def test_complete_reset_external_revoke_false_fails_before_password_update(monkeypatch, caplog):
    events = []

    async def failed(request, user_id):
        events.append("external_revoke")
        return False

    with caplog.at_level(logging.WARNING, logger=password_recovery._LOG.name):
        response, db = _run_reset(monkeypatch, events, failed)
    assert response.status_code == 503
    assert json.loads(response.body)["error"]["code"] == "password_recovery_unavailable"
    assert events == ["end_sessions", "external_revoke"]
    assert db.batch_calls == 0
    assert _records(caplog, password_recovery._LOG) == []


def test_complete_reset_normal_revokes_before_committing_and_succeeds(monkeypatch, caplog):
    events = []
    calls = []

    async def ok(request, user_id):
        events.append("external_revoke")
        calls.append(user_id)
        return True

    with caplog.at_level(logging.WARNING, logger=password_recovery._LOG.name):
        response, db = _run_reset(monkeypatch, events, ok)
    assert response.status_code == 200
    body = json.loads(response.body)
    assert body["ok"] is True and body["product_user_id"] == USER
    assert calls == [USER]
    assert events == ["end_sessions", "external_revoke", "password_batch"]
    assert db.batch_calls == 1
    assert _records(caplog, password_recovery._LOG) == []


# --- 3. shared_login_flow: pending revocation failure blocks login/refresh --------------


class _Crypto:
    async def sign(self, key, data):
        return b"x" * 64


def _request(*, query="", cookie="", origin=None, app_state=None):
    headers = [(b"cookie", cookie.encode())]
    if origin:
        headers.append((b"origin", origin.encode()))
    scope = {
        "type": "http", "method": "GET", "path": "/auth/shared/callback",
        "query_string": query.encode(), "headers": headers,
    }
    if app_state is not None:
        scope["app"] = SimpleNamespace(state=app_state)
    return Request(scope)


def _flow(issued):
    async def exchange(url, data):
        return {"access_token": "synthetic-access", "refresh_token": "synthetic-refresh"}

    async def resolve(request, access):
        return USER

    async def issue_session(request, user, access, refresh):
        issued.append(user)
        return RedirectResponse("/", status_code=302)

    return SharedLoginFlow(
        state_key=b"k" * 32, client_id="b62", kid="synthetic",
        client_jwk={"kty": "EC", "crv": "P-256", "x": "x", "y": "y", "d": "d"},
        operator_guard=lambda request: True, legacy_user=lambda request: None,
        comparator=lambda *args: None, exchange=exchange, crypto=_Crypto(),
        resolve_account=resolve, issue_session=issue_session, clock=lambda: 1000,
    )


def _login(monkeypatch, *, shared, external=None):
    issued = []

    async def external_ok(request, user_id):
        return True

    monkeypatch.setattr(shared_session_revoke, "flush_pending", shared)
    if external is not None:
        monkeypatch.setattr(external_token_revoke, "flush_pending", external)
    flow = _flow(issued)

    async def go():
        start = await flow.start_login(_request(app_state=SimpleNamespace()))
        state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
        cookie = start.headers["set-cookie"].split(";", 1)[0]
        return await flow.finish_login(_request(
            query=urlencode({"state": state, "code": "synthetic-code"}),
            cookie=cookie, app_state=SimpleNamespace(),
        ))

    return asyncio.run(go()), issued


def test_finish_login_shared_revoke_exception_blocks_before_issue_session(monkeypatch, caplog):
    logger = logging.getLogger("app.shared_login_flow")

    async def broken(request, user_id):
        raise RuntimeError(SECRET)

    with caplog.at_level(logging.WARNING, logger=logger.name):
        response, issued = _login(monkeypatch, shared=broken)
    assert response.status_code == 503
    assert response.headers["x-padiem-login-code"] == "issue_session.session_revocation_pending_failed"
    assert issued == []
    _only_entry(
        caplog, logger,
        event="shared_login_flow", stage="finish_shared_session_revoke_flush",
        exception="RuntimeError",
    )


def test_finish_login_shared_revoke_false_blocks_before_issue_session(monkeypatch):
    async def failed(request, user_id):
        return False

    response, issued = _login(monkeypatch, shared=failed)
    assert response.status_code == 503
    assert issued == []


def test_finish_login_normal_path_issues_session_without_warning(monkeypatch, caplog):
    async def ok(request, user_id):
        return True

    logger = logging.getLogger("app.shared_login_flow")
    with caplog.at_level(logging.WARNING, logger=logger.name):
        response, issued = _login(monkeypatch, shared=ok)
    assert response.status_code == 302
    assert issued == [USER]
    assert _records(caplog, logger) == []


def test_finish_login_external_flush_exception_logs_but_keeps_login(monkeypatch, caplog):
    async def ok(request, user_id):
        return True

    async def broken(request, user_id):
        raise RuntimeError(SECRET)

    logger = logging.getLogger("app.shared_login_flow")
    with caplog.at_level(logging.WARNING, logger=logger.name):
        response, issued = _login(monkeypatch, shared=ok, external=broken)
    assert response.status_code == 302
    assert issued == [USER]
    _only_entry(
        caplog, logger,
        event="shared_login_flow", stage="finish_external_token_revoke_flush",
        exception="RuntimeError",
    )


def _refresh(monkeypatch, *, shared, external=None):
    async def external_ok(request, user_id):
        return True

    monkeypatch.setattr(shared_session_revoke, "flush_pending", shared)
    monkeypatch.setattr(external_token_revoke, "flush_pending", external or external_ok)
    issued = []
    flow = _flow(issued)

    async def go():
        return await flow.refresh(_request(
            cookie=REFRESH_COOKIE + "=synthetic-refresh",
            origin="https://chat.padiem.net",
            app_state=SimpleNamespace(settings=SimpleNamespace(local_verify_enabled=False)),
        ))

    return asyncio.run(go())


def test_refresh_shared_revoke_exception_blocks_and_keeps_no_new_cookies(monkeypatch, caplog):
    logger = logging.getLogger("app.shared_login_flow")

    async def broken(request, user_id):
        raise RuntimeError(SECRET)

    with caplog.at_level(logging.WARNING, logger=logger.name):
        response = _refresh(monkeypatch, shared=broken)
    assert response.status_code == 503
    assert json.loads(response.body)["error"] == "authentication_unavailable"
    assert response.headers.getlist("set-cookie") == []
    _only_entry(
        caplog, logger,
        event="shared_login_flow", stage="refresh_shared_session_revoke_flush",
        exception="RuntimeError",
    )


def test_refresh_shared_revoke_false_blocks_and_keeps_no_new_cookies(monkeypatch):
    async def failed(request, user_id):
        return False

    response = _refresh(monkeypatch, shared=failed)
    assert response.status_code == 503
    assert json.loads(response.body)["error"] == "authentication_unavailable"
    assert response.headers.getlist("set-cookie") == []


def test_refresh_normal_path_issues_cookies_without_warning(monkeypatch, caplog):
    async def ok(request, user_id):
        return True

    logger = logging.getLogger("app.shared_login_flow")
    with caplog.at_level(logging.WARNING, logger=logger.name):
        response = _refresh(monkeypatch, shared=ok)
    assert response.status_code == 200
    assert response.headers.getlist("set-cookie")
    assert _records(caplog, logger) == []


def test_refresh_external_flush_exception_logs_but_keeps_refresh(monkeypatch, caplog):
    async def ok(request, user_id):
        return True

    async def broken(request, user_id):
        raise RuntimeError(SECRET)

    logger = logging.getLogger("app.shared_login_flow")
    with caplog.at_level(logging.WARNING, logger=logger.name):
        response = _refresh(monkeypatch, shared=ok, external=broken)
    assert response.status_code == 200
    assert response.headers.getlist("set-cookie")
    _only_entry(
        caplog, logger,
        event="shared_login_flow", stage="refresh_external_token_revoke_flush",
        exception="RuntimeError",
    )
