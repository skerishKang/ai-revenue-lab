"""A temporary failure during a login renewal must not end the 30-day login.

The authority spends the old refresh credential as soon as it answers and accepts it
again for 30 seconds only. These cases use a model of its rotation (one successor, a
30-second grace, any later replay ends the session) and one browser cookie jar.
"""
from __future__ import annotations

import asyncio
from http.cookies import SimpleCookie
import json
import sqlite3
from types import SimpleNamespace

import httpx
import pytest
from starlette.requests import Request

from app import httpx_compat
from app.d1_sqlite import SqliteD1
from app.shared_auth_adapter import SharedAuthUnavailable
from app.shared_auth_compare_flow import exchange_with_httpx
from app.shared_login_flow import (
    ACCESS_COOKIE, MARKER_COOKIE, REFRESH_COOKIE, SharedLoginFlow)

USER = "synthetic-user"


class Authority:
    def __init__(self) -> None:
        self.now, self.count, self.revoked = 0, 1, False
        self.tokens = {"r1": {"used_at": None, "next": None}}

    def __call__(self, url, data):
        token = self.tokens.get(data["refresh_token"])
        if self.revoked or token is None:
            raise ValueError("invalid_grant")
        if token["used_at"] is not None:
            successor = self.tokens[token["next"]]
            if self.now >= token["used_at"] + 30 or successor["used_at"] is not None:
                self.revoked = True
                raise ValueError("invalid_grant")
        else:
            self.count += 1
            token.update(used_at=self.now, next=f"r{self.count}")
            self.tokens[token["next"]] = {"used_at": None, "next": None}
        return {"access_token": "access-" + token["next"], "refresh_token": token["next"]}


class Browser:
    """Keeps the cookies the answers set; ``lost`` drops an answer on the way."""

    def __init__(self, authority, resolve=lambda *args: USER, db=None, settings=None):
        self.jar = {REFRESH_COOKIE: "r1", MARKER_COOKIE: "1"}
        self.app = SimpleNamespace(state=SimpleNamespace(
            account_data_db=db, settings=settings))
        self.flow = SharedLoginFlow(
            state_key=b"x" * 32, client_id="b62", kid="test",
            client_jwk={"kty": "EC", "crv": "P-256", "x": "x", "y": "y", "d": "d"},
            operator_guard=lambda request: True, legacy_user=lambda request: None,
            comparator=lambda *args: None, exchange=authority,
            crypto=SimpleNamespace(sign=self._sign), resolve_account=resolve,
            issue_session=lambda *args: None, clock=lambda: 1000)

    @staticmethod
    async def _sign(key, data):
        return b"x" * 64

    async def renew(self, *, lost=False):
        cookies = "; ".join(f"{name}={value}" for name, value in self.jar.items())
        response = await self.flow.refresh(Request({
            "type": "http", "method": "POST", "path": "/auth/shared/refresh",
            "query_string": b"", "app": self.app, "headers": [
                (b"cookie", cookies.encode()), (b"origin", b"https://chat.padiem.net")]}))
        if not lost:
            for header in response.headers.getlist("set-cookie"):
                for name, morsel in SimpleCookie(header).items():
                    if morsel["max-age"] == "0":
                        self.jar.pop(name, None)
                    else:
                        self.jar[name] = morsel.value
        return response


def failing_then_ok(error):
    calls = []

    async def resolve(request, access):
        calls.append(access)
        if len(calls) == 1:
            raise error
        return USER

    return resolve


def adapter_error(cause):
    """The exact shape SharedChatAuth.user_id raises: a closed error with its cause."""
    try:
        raise SharedAuthUnavailable("shared_auth_failed") from cause
    except SharedAuthUnavailable as error:
        return error


def coded(code):
    error = RuntimeError("synthetic")
    error.code = code
    return error


TEMPORARY = [
    TimeoutError("slow"), ConnectionError("down"), httpx.ReadTimeout("slow"),
    sqlite3.OperationalError("database is locked"), ValueError("invalid_jwks"),
    coded("control_plane_identity_unavailable"), coded("control_plane_rpc_invalid"),
    coded("service_rpc_http_failed"), coded("service_rpc_rate_limited"),
]


@pytest.mark.parametrize("cause", TEMPORARY, ids=lambda e: getattr(e, "code", type(e).__name__))
@pytest.mark.asyncio
async def test_a_temporary_account_check_failure_keeps_the_login(cause):
    authority = Authority()
    browser = Browser(authority, failing_then_ok(adapter_error(cause)))
    first = await browser.renew()
    assert first.status_code == 503
    # Nothing opens yet: only the renewed refresh credential is handed over.
    assert ACCESS_COOKIE not in browser.jar and browser.jar[REFRESH_COOKIE] == "r2"
    assert len(first.headers.getlist("set-cookie")) == 1

    authority.now = 60
    assert (await browser.renew()).status_code == 200
    assert browser.jar[ACCESS_COOKIE] == "access-r3" and not authority.revoked


@pytest.mark.parametrize("code", [
    "canonical_product_identity_link_not_active",
    "canonical_product_identity_link_not_found", "missing_product_link", "reverse_lookup_failed",
])
@pytest.mark.asyncio
async def test_an_inactive_or_missing_account_does_not_get_the_renewed_cookie(code):
    async def refused(request, access):
        raise adapter_error(coded(code))

    authority = Authority()
    browser = Browser(authority, refused)
    response = await browser.renew()
    assert response.status_code == 503 and not response.headers.getlist("set-cookie")
    authority.now = 60
    assert (await browser.renew()).status_code == 401
    assert browser.jar == {}


@pytest.mark.asyncio
async def test_a_closed_account_refusal_still_clears_the_login():
    async def refused(request, access):
        raise ValueError("unknown_account")

    browser = Browser(Authority(), refused)
    assert (await browser.renew()).status_code == 401
    assert browser.jar == {}


def pending_database(*, table=True):
    connection = sqlite3.connect(":memory:", check_same_thread=False)
    connection.row_factory = sqlite3.Row
    if table:
        connection.execute(
            "CREATE TABLE shared_session_revoke_pending"
            " (user_id TEXT PRIMARY KEY, created_at TEXT, attempts INTEGER)")
        connection.execute("INSERT INTO shared_session_revoke_pending VALUES (?, 't', 1)", (USER,))
    return SqliteD1(connection)


@pytest.mark.parametrize("table", [True, False], ids=["revocation_fails", "revocation_unknown"])
@pytest.mark.asyncio
async def test_an_unconfirmed_credential_change_never_hands_over_the_renewed_cookie(
        monkeypatch, table):
    monkeypatch.setattr("app.shared_session_revoke._RPC_RETRY_DELAY_SECONDS", 0)
    authority = Authority()
    browser = Browser(authority, db=pending_database(table=table))
    response = await browser.renew()
    assert response.status_code == 503 and not response.headers.getlist("set-cookie")
    authority.now = 60
    assert (await browser.renew()).status_code == 401
    assert browser.jar == {}


def answering(monkeypatch, status, body):
    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, *args, **kwargs):
            return self.Answer()

        class Answer:
            status_code = status

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def aiter_bytes(self):
                yield body

    monkeypatch.setattr(httpx_compat, "AsyncClient", lambda **kwargs: Client())


@pytest.mark.parametrize("status,body", [
    (200, b"{}"), (200, b'{"access_token":"a"}'), (200, b"[]"), (200, b"<html>"),
    (400, b""), (400, b"<html>"), (401, b'{"error":"invalid_client"}'),
    (408, b"{}"), (429, b'{"error":"rate_limited"}'), (500, b"{}"), (503, b"{}"),
])
@pytest.mark.asyncio
async def test_a_broken_or_busy_authority_answer_keeps_the_cookies(monkeypatch, status, body):
    answering(monkeypatch, status, body)
    browser = Browser(exchange_with_httpx)
    before = dict(browser.jar)
    response = await browser.renew()
    assert response.status_code == 503 and browser.jar == before


@pytest.mark.parametrize("reason", ["invalid_grant", "unauthorized_client"])
@pytest.mark.asyncio
async def test_a_real_authority_refusal_clears_the_cookies(monkeypatch, reason):
    answering(monkeypatch, 400, json.dumps({"error": reason}).encode())
    browser = Browser(exchange_with_httpx)
    assert (await browser.renew()).status_code == 401
    assert browser.jar == {}


@pytest.mark.parametrize("down", [False, True], ids=["healthy", "account_check_down"])
@pytest.mark.asyncio
async def test_two_tabs_renewing_together_end_up_with_the_same_cookie(down):
    healthy = []

    async def resolve(request, access):
        await asyncio.sleep(0)
        if down and not healthy:
            raise TimeoutError
        return USER

    authority = Authority()
    browser = Browser(authority, resolve)
    answers = await asyncio.gather(browser.renew(), browser.renew())
    assert [a.status_code for a in answers] == [503 if down else 200] * 2
    assert browser.jar[REFRESH_COOKIE] == "r2"
    healthy.append(True)
    authority.now = 60
    assert (await browser.renew()).status_code == 200 and not authority.revoked


@pytest.mark.asyncio
async def test_an_answer_lost_on_the_way_is_recovered_only_inside_the_grace():
    authority = Authority()
    browser = Browser(authority)
    await browser.renew(lost=True)
    authority.now = 20
    assert (await browser.renew()).status_code == 200 and browser.jar[REFRESH_COOKIE] == "r2"

    # The server cannot reach a browser that never got the answer: after the
    # authority's 30 seconds the login ends, exactly as before.
    late = Authority()
    browser = Browser(late)
    await browser.renew(lost=True)
    late.now = 31
    assert (await browser.renew()).status_code == 401
