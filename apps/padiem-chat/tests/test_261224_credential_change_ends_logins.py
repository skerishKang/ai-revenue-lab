"""A password change ends every login made before it, and only those.

The model authority keeps sessions, one-successor rotation and the revoke call. Two
workers share one SQLite file. A change "lands" at a chosen moment of a renewal that
another worker is still answering.
"""
from __future__ import annotations

from http.cookies import SimpleCookie
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlparse

import pytest
from starlette.requests import Request
from starlette.responses import RedirectResponse

from _support import password_change, password_reset
from app import password_rpc, shared_login_flow
from app.auth_validation_cache import SqliteAuthValidationCache
from app.d1_sqlite import SqliteD1, connect
from app.password_auth import verify_password
from app.shared_login_flow import (
    ACCESS_COOKIE, REFRESH_COOKIE, SharedLoginFlow, issue_shared_cookies)
from app.shared_session_revoke import (
    flush_pending, has_pending, revoke_after_credential_change)

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"
USER, OTHER = "usr_" + "a" * 32, "usr_" + "b" * 32
SECRET = "synthetic-account-delete-secret-32chars"
BOTH = pytest.mark.parametrize("local", [False, True], ids=["local_off", "local_on"])


class Authority:
    def __init__(self):
        self.sessions, self.down = {}, False

    def login(self, user=USER):
        sid = f"s{len(self.sessions) + 1}"
        self.sessions[sid] = {"user": user, "turn": 1, "revoked": False}
        return sid

    def answer(self, sid):
        turn = self.sessions[sid]["turn"]
        return {"access_token": f"access.{sid}.{turn}", "refresh_token": f"refresh.{sid}.{turn}"}

    def exchange(self, url, data):
        if data["grant_type"] == "authorization_code":
            return self.answer(self.login(data["code"]))
        _, sid, turn = data["refresh_token"].split(".")
        session = self.sessions[sid]
        if session["revoked"] or int(turn) != session["turn"]:
            session["revoked"] = True
            raise ValueError("invalid_grant")
        session["turn"] += 1
        return self.answer(sid)

    async def revoke(self, *, body, **_):
        if self.down:
            return SimpleNamespace(status_code=503, json=dict)
        for session in self.sessions.values():
            if session["user"].encode() in body:
                session["revoked"] = True
        return SimpleNamespace(status_code=200, json=lambda: {"ok": True, "revoked_sessions": 1})


class Worker:
    def __init__(self, path, authority, local):
        self.connection = connect(str(path))
        db = SqliteD1(self.connection)
        self.cache = SqliteAuthValidationCache(db)
        self.authority, self.during = authority, {}
        self.app = SimpleNamespace(state=SimpleNamespace(
            account_data_db=db, auth_validation_cache=self.cache,
            account_delete_rpc_transport=authority.revoke,
            settings=SimpleNamespace(account_delete_rpc_secret=SECRET, local_verify_enabled=local)))
        self.request = SimpleNamespace(app=self.app)
        self.flow = SharedLoginFlow(
            state_key=b"x" * 32, client_id="b62", kid="test",
            client_jwk={"kty": "EC", "crv": "P-256", "x": "x", "y": "y", "d": "d"},
            operator_guard=lambda request: True, legacy_user=lambda request: None,
            comparator=lambda *args: None, exchange=authority.exchange,
            crypto=SimpleNamespace(sign=self._sign), resolve_account=self._resolve,
            issue_session=self._issue, clock=lambda: 1000)
        self.flow.auth = SimpleNamespace(verifier=SimpleNamespace(verify=self._verify))

    @staticmethod
    async def _sign(key, data):
        return b"x" * 64

    async def _verify(self, access):
        sid = access.split(".")[1]
        return {"sessionId": sid, "accountId": "sub_" + self.authority.sessions[sid]["user"],
                "expiresAt": 2000}

    async def land(self, moment):
        if moment in self.during:
            await self.during.pop(moment)()

    async def _resolve(self, request, access):
        await self.land("account_check")
        return self.authority.sessions[access.split(".")[1]]["user"]

    async def _issue(self, request, user, access, refresh):
        await self.land("issue")
        return issue_shared_cookies(RedirectResponse("/", status_code=302), access, refresh)

    def http(self, method, path, jar, query=""):
        cookies = "; ".join(f"{name}={value}" for name, value in jar.items())
        return Request({
            "type": "http", "method": method, "path": path, "query_string": query.encode(),
            "app": self.app, "headers": [
                (b"cookie", cookies.encode()), (b"origin", b"https://chat.padiem.net")]})

    async def renew(self, jar):
        return keep(jar, await self.flow.refresh(self.http("POST", "/auth/shared/refresh", jar)))

    async def sign_in(self, jar, user=USER):
        start = keep(jar, await self.flow.start_login(self.http("GET", "/auth/shared/start", jar)))
        state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
        return keep(jar, await self.flow.finish_login(self.http(
            "GET", "/auth/shared/callback", jar, urlencode({"state": state, "code": user}))))

    async def allowed(self, sid, user=USER):
        return not await self.cache.is_revoked(session_ids=(sid,), user_id=user)


def keep(jar, response):
    for header in response.headers.getlist("set-cookie"):
        for name, morsel in SimpleCookie(header).items():
            if morsel["max-age"] == "0":
                jar.pop(name, None)
            else:
                jar[name] = morsel.value
    return response


@pytest.fixture
def host(tmp_path, monkeypatch):
    path = tmp_path / "chat.sqlite3"
    connection = connect(str(path))
    for name in ("087_auth_validation_cache.sql", "088_shared_account_link_cache.sql",
                 "106_shared_session_revoke_pending.sql"):
        connection.executescript((MIGRATIONS / name).read_text(encoding="utf-8"))
    connection.close()
    authority, workers = Authority(), []
    attached = []

    async def attach(response, request, *, user_id, **_):
        attached.append(user_id)
        await request.app.worker.land("attach")
        response.set_cookie("chat_session", "attached")

    monkeypatch.setattr(shared_login_flow, "chat_session_reattach_needed", lambda request: True)
    monkeypatch.setattr(shared_login_flow, "attach_chat_default_session", attach)

    def worker(local):
        made = Worker(path, authority, local)
        made.app.worker = made
        workers.append(made)
        return made

    yield SimpleNamespace(authority=authority, worker=worker, attached=attached)
    for made in workers:
        made.connection.close()


def old_login(host, user=USER):
    sid = host.authority.login(user)
    return sid, {REFRESH_COOKIE: f"refresh.{sid}.1"}


async def leave_pending(host, worker):
    host.authority.down = True
    assert await revoke_after_credential_change(worker.request, USER) is False
    host.authority.down = False


def assert_ended(response, jar):
    assert response.status_code == 401
    assert jar == {}


@BOTH
async def test_a_renewal_that_ends_the_pending_logins_ends_with_them(host, local):
    worker = host.worker(local)
    _, jar = old_login(host)
    await leave_pending(host, worker)
    assert_ended(await worker.renew(jar), jar)
    assert host.attached == []
    assert await has_pending(worker.request, USER) is False


@BOTH
async def test_two_workers_renewing_on_a_pending_change_both_end(host, local):
    one, two = host.worker(local), host.worker(local)
    _, first = old_login(host)
    sid, second = old_login(host)
    await leave_pending(host, one)
    answers = []

    async def other_worker_renews():
        answers.append(await one.renew(first))

    two.during["account_check"] = other_worker_renews
    assert_ended(await two.renew(second), second)
    assert_ended(answers[0], first)
    if local:
        assert await two.allowed(sid) is False


@BOTH
@pytest.mark.parametrize("moment", ["account_check", "attach"])
async def test_a_change_that_lands_during_a_renewal_ends_it(host, local, moment):
    one, two = host.worker(local), host.worker(local)
    sid, jar = old_login(host)

    async def change():
        if local:
            await one.cache.record_revocation(user_ids=(USER,))
        assert await revoke_after_credential_change(one.request, USER) is True

    two.during[moment] = change
    assert_ended(await two.renew(jar), jar)
    if local:
        assert await two.allowed(sid) is False


@BOTH
async def test_a_change_that_lands_during_a_login_does_not_let_it_in(host, local):
    one, two = host.worker(local), host.worker(local)
    jar = {}

    async def change():
        assert await revoke_after_credential_change(one.request, USER) is True

    two.during["issue"] = change
    assert (await two.sign_in(jar)).status_code == 503
    assert ACCESS_COOKIE not in jar and REFRESH_COOKIE not in jar
    # The next login is a new one and stays.
    assert (await two.sign_in(jar)).status_code == 302
    assert (await two.renew(jar)).status_code == 200


async def test_an_answer_sent_just_before_the_change_opens_nothing_after_it(host):
    worker = host.worker(True)
    sid, jar = old_login(host)
    # The change notes the member first; the renewal answers; then the authority ends it.
    await worker.cache.record_revocation(user_ids=(USER,))
    assert (await worker.renew(jar)).status_code == 200
    assert await revoke_after_credential_change(worker.request, USER) is True
    assert await worker.allowed(sid) is False
    assert (await worker.renew(jar)).status_code == 401


@BOTH
async def test_the_login_made_after_the_change_stays(host, local):
    worker = host.worker(local)
    _, old = old_login(host)
    if local:
        await worker.cache.record_revocation(user_ids=(USER,))
    assert await revoke_after_credential_change(worker.request, USER) is True
    jar = {}
    assert (await worker.sign_in(jar)).status_code == 302
    for _ in range(3):
        assert (await worker.renew(jar)).status_code == 200
    assert_ended(await worker.renew(old), old)
    assert (await worker.renew(jar)).status_code == 200
    if local:
        assert await worker.allowed(jar[ACCESS_COOKIE].split(".")[1]) is True


async def test_an_email_login_after_a_pending_change_stays(host, monkeypatch):
    worker = host.worker(False)
    await leave_pending(host, worker)
    credential = SimpleNamespace(
        user=SimpleNamespace(id=USER), password_hash="synthetic", locked_until=None, failed_attempts=0)

    async def found(*_):
        return credential

    monkeypatch.setattr(password_rpc, "verify_password_async", found)
    store = SimpleNamespace(find_password_credential=found, reset_password_failures=found)
    body = {"email": "member@example.test", "password": "synthetic-pass-1"}

    host.authority.down = True
    refused = await password_rpc._verify_credentials(worker.request, store, body)
    assert refused.status_code == 503
    host.authority.down = False
    assert (await password_rpc._verify_credentials(worker.request, store, body)).status_code == 200
    jar = {}
    assert (await worker.sign_in(jar)).status_code == 302
    assert (await worker.renew(jar)).status_code == 200


@BOTH
async def test_a_login_ended_by_its_own_retry_is_asked_again_at_once(host, local):
    worker = host.worker(local)
    await leave_pending(host, worker)
    jar = {}
    assert (await worker.sign_in(jar)).status_code == 503
    assert ACCESS_COOKIE not in jar and REFRESH_COOKIE not in jar
    assert (await worker.sign_in(jar)).status_code == 302
    assert (await worker.renew(jar)).status_code == 200


@BOTH
async def test_a_member_who_changed_nothing_is_never_ended(host, local):
    one, two = host.worker(local), host.worker(local)
    _, jar = old_login(host, OTHER)
    _, busy = old_login(host)
    await leave_pending(host, one)

    async def another_member_changes():
        assert await flush_pending(one.request, USER) is True

    two.during["account_check"] = another_member_changes
    for _ in range(3):
        assert (await two.renew(jar)).status_code == 200
    assert_ended(await two.renew(busy), busy)


@BOTH
async def test_an_unreadable_note_opens_nothing_but_keeps_the_login(host, local, monkeypatch):
    worker = host.worker(local)
    _, jar = old_login(host)
    real = worker.cache.credential_changed_since

    async def locked(*_):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(worker.cache, "credential_changed_since", locked)
    response = await worker.renew(jar)
    assert response.status_code == 503 and set(jar) == {REFRESH_COOKIE}
    monkeypatch.setattr(worker.cache, "credential_changed_since", real)
    assert (await worker.renew(jar)).status_code == 200


@BOTH
async def test_an_unreadable_pending_row_gives_no_new_key(host, local):
    worker = host.worker(local)
    _, jar = old_login(host)
    worker.connection.execute("DROP TABLE shared_session_revoke_pending")
    before = dict(jar)
    assert (await worker.renew(jar)).status_code == 503
    assert jar == before


async def test_a_note_that_cannot_be_written_keeps_the_retry(host):
    worker = host.worker(False)
    worker.connection.execute("DROP TABLE auth_validation_cache")
    assert await revoke_after_credential_change(worker.request, USER) is False
    assert await has_pending(worker.request, USER) is True
    assert await flush_pending(worker.request, USER) is False
    assert await has_pending(worker.request, USER) is True


@pytest.mark.parametrize("route", ["change", "reset"])
def test_a_login_with_the_old_password_during_the_change_is_ended(route):
    support = password_change if route == "change" else password_reset
    db, ids = support.seed_db()
    authority = Authority()
    if route == "change":
        app, settings, _ = support.build_app(db)
    else:
        delivery = support.RecordingDelivery()
        app, _ = support.build_app(db, delivery=delivery)
    object.__setattr__(app.state.settings, "account_delete_rpc_secret", SECRET)
    app.state.account_delete_rpc_transport = authority.revoke
    app.state.account_data_db = db
    store, real = app.state.history_store, app.state.history_store.update_password_credential

    async def old_password_still_works(user_id, encoded):
        credential = await store.find_password_credential_by_user_id(user_id)
        assert verify_password(password_change.CURRENT_PASSWORD, credential.password_hash)
        authority.login(user_id)
        await real(user_id, encoded)

    store.update_password_credential = old_password_still_works
    if route == "change":
        from app.auth import create_session_token
        response = support.call(
            app, settings, "POST", "/api/auth/password/change",
            token=create_session_token(
                settings, ids["member"], canonical_session_id="synthetic-canonical-session"),
            body={"current_password": support.CURRENT_PASSWORD, "new_password": support.NEW_PASSWORD})
    else:
        support.request_reset(app, ids["member_email"])
        response = support.confirm_reset(app, support._token_from_mail(delivery))
    assert response.status_code == 200, response.text
    assert [session["revoked"] for session in authority.sessions.values()] == [True]
