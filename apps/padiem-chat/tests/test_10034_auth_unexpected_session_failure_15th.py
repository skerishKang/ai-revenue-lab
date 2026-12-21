"""#10034 15차: 가입·로그인에서 정식 세션 기록이 예상 밖으로 실패하면 쿠키를 내주지 않는다.

정식 저장소가 묶인 배포에서 정식 세션을 못 세우면 쿠키를 아예 내주지 않는다(감사 H2).
그 규칙은 `CanonicalSessionEstablishmentFailed`만 지켰고, 그 밖의 예외는 정식 번호 없이
쿠키를 내주고 있었다. 이제 같은 503 `auth_storage_error`로 닫고, 예외 종류와 자리를 한 줄 남긴다
(메시지는 남기지 않는다). 가입은 계정을 되돌리지 않고 쿠키만 안 준다. 정식 저장소가 없는 배포는
그대로 정식 번호 없는 쿠키를 받는다.
"""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

from app import auth_routes
from app.auth import SESSION_COOKIE, decode_session_claims
from _support.password_change import (
    CURRENT_PASSWORD,
    NEW_PASSWORD,
    build_app,
    call,
    seed_db,
)
from _support.swallowed_failure_evidence import (
    assert_silent,
    broken,
    only_entry,
    records,
    returns,
)

AUTH_LOG = auth_routes._LOG.name
NEWCOMER = "newcomer@example.test"


def _cookies(response):
    return [
        header.split(";", 1)[0].split("=", 1)[1]
        for header in response.headers.get_list("set-cookie")
        if header.startswith(SESSION_COOKIE + "=")
    ]


def _stages(caplog):
    return [json.loads(record.getMessage())["stage"] for record in records(caplog, AUTH_LOG)]


NEW_STAGES = {"password_register_canonical_session", "password_login_canonical_session"}


def _bound_authority(monkeypatch, app):
    """정식 저장소가 묶인 배포. 세션 번호가 없는 결과가 와서 마지막 줄에서 예외가 난다."""
    app.state.control_plane_identity_authority = object()
    app.state.identity_shadow_store = SimpleNamespace(save_projection=returns(None))
    monkeypatch.setattr(
        auth_routes, "bridge_trusted_product_auth",
        returns(SimpleNamespace(auth_session=SimpleNamespace())))


def _refuse_establishment(monkeypatch):
    async def refused(*args, **kwargs):
        raise auth_routes.CanonicalSessionEstablishmentFailed("refused")

    monkeypatch.setattr(auth_routes, "_write_identity_shadow_after_login", refused)


def _mail_spy(monkeypatch):
    sent = []

    async def deliver(request, user_id):
        sent.append(user_id)

    monkeypatch.setattr(auth_routes, "deliver_after_signup", deliver)
    return sent


# --- password_register ---------------------------------------------------------------

def _register(monkeypatch, prepare=None):
    sent = _mail_spy(monkeypatch)
    db, _ids = seed_db()
    app, settings, _authority = build_app(db)
    if prepare is not None:
        prepare(app)
    response = call(app, settings, "POST", "/api/auth/password/register", body={
        "email": NEWCOMER, "password": NEW_PASSWORD, "name": "Newcomer"})
    return response, db, settings, sent


def _accounts(db):
    return db.conn.execute(
        "SELECT count(*) FROM users WHERE email=?", (NEWCOMER,)).fetchone()[0]


def test_register_unexpected_session_failure_refuses_the_cookie_and_logs(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=AUTH_LOG):
        response, db, _settings, sent = _register(
            monkeypatch, lambda app: _bound_authority(monkeypatch, app))
    assert response.status_code == 503, response.text
    assert response.json()["error"]["code"] == "auth_storage_error"
    assert _cookies(response) == []
    assert _accounts(db) == 1  # 계정은 되돌리지 않는다
    assert sent == []
    entry = only_entry(
        caplog, AUTH_LOG, event="auth_routes",
        stage="password_register_canonical_session", exception="AttributeError")
    assert entry["at"].startswith("auth_routes.py:")


def test_register_refused_establishment_still_refuses_without_a_line(monkeypatch, caplog):
    _refuse_establishment(monkeypatch)
    with caplog.at_level(logging.WARNING, logger=AUTH_LOG):
        response, db, _settings, sent = _register(monkeypatch)
    assert response.status_code == 503, response.text
    assert response.json()["error"]["code"] == "auth_storage_error"
    assert _cookies(response) == []
    assert _accounts(db) == 1
    assert sent == []
    assert_silent(caplog, AUTH_LOG)


def test_register_without_a_canonical_store_keeps_the_cookie_only_session(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=AUTH_LOG):
        response, db, settings, sent = _register(monkeypatch)
    assert response.status_code == 200, response.text
    cookies = _cookies(response)
    assert len(cookies) == 1
    claims = decode_session_claims(settings, cookies[0])
    assert claims is not None and claims.canonical_session_id is None
    assert _accounts(db) == 1
    assert len(sent) == 1
    # 이 환경은 정식 저장소가 없어 다른 자리의 기록은 있을 수 있다. 새 자리만 없어야 한다.
    assert NEW_STAGES.isdisjoint(_stages(caplog))


# --- password_login ------------------------------------------------------------------

def _login(monkeypatch, prepare=None):
    db, ids = seed_db()
    app, settings, _authority = build_app(db)
    if prepare is not None:
        prepare(app)
    response = call(app, settings, "POST", "/api/auth/password/login", body={
        "identifier": ids["member_email"], "password": CURRENT_PASSWORD})
    return response, settings


def test_login_unexpected_session_failure_refuses_the_cookie_and_logs(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=AUTH_LOG):
        response, _settings = _login(
            monkeypatch, lambda app: _bound_authority(monkeypatch, app))
    assert response.status_code == 503, response.text
    assert response.json()["error"]["code"] == "auth_storage_error"
    assert _cookies(response) == []
    entry = only_entry(
        caplog, AUTH_LOG, event="auth_routes",
        stage="password_login_canonical_session", exception="AttributeError")
    assert entry["at"].startswith("auth_routes.py:")


def test_login_refused_establishment_still_refuses_without_a_line(monkeypatch, caplog):
    _refuse_establishment(monkeypatch)
    with caplog.at_level(logging.WARNING, logger=AUTH_LOG):
        response, _settings = _login(monkeypatch)
    assert response.status_code == 503, response.text
    assert response.json()["error"]["code"] == "auth_storage_error"
    assert _cookies(response) == []
    assert_silent(caplog, AUTH_LOG)


def test_login_without_a_canonical_store_keeps_the_cookie_only_session(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=AUTH_LOG):
        response, settings = _login(monkeypatch)
    assert response.status_code == 200, response.text
    cookies = _cookies(response)
    assert len(cookies) == 1
    claims = decode_session_claims(settings, cookies[0])
    assert claims is not None and claims.canonical_session_id is None
    assert NEW_STAGES.isdisjoint(_stages(caplog))
