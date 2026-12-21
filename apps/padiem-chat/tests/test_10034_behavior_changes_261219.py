"""#10034: behavior changes at the five swallowed-failure sites.

1. session_identity_cache.invalidate_for_target_change: bump failure is logged
   and local invalidation still succeeds.
2. account_object_cleanup.delete_account_objects: a failed object key is logged
   and handed to the existing account-deletion pending retry path.
3. auth_routes._revoke_canonical_session: cache invalidation failure is logged,
   retried once in the same request, and answers 503 when the retry also fails.
4. auth_routes._revoke_canonical_session: denylist recording failure is logged
   and the response stays successful.
5. mcp_oauth.switch_account: shared-cookie cleanup failure is logged and every
   shared cookie deletion header is still attached.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from types import SimpleNamespace
from urllib.parse import urlencode

from starlette.requests import Request

from app import (
    account_object_cleanup,
    auth_routes,
    auth_shadow_verify,
    auth_validation_cache,
    mcp_oauth,
    pc_scope_cache,
    session_identity_cache,
    shared_login_flow,
    worker_cache_generation,
)
from app.account_cleanup_pending import CleanupPorts, drain as drain_cleanup, item_id
from app.auth import SESSION_COOKIE, create_session_token
from app.config import Settings
from app.history import D1HistoryStore
from app.main import create_app
from _support.password_change import (
    CURRENT_PASSWORD,
    NEW_PASSWORD,
    call as change_call,
    password_settings,
    seed_db as seed_change_db,
)

MARK = "fixture-message-must-not-leak"
USER_ID = "usr_fixture_behavior_10034"
SID = "authsession:b62:fixture-behavior-10034"
SWITCH_BASE = "https://chat.example.test"
SWITCH_TARGET = "/oauth/authorize?state=fixture-state"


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
    assert (entry["event"], entry["stage"], entry["exception"]) == (
        event, stage, exception)
    assert entry["at"]
    return entry


def _entries(caplog, logger, *, event, stage):
    records = _records(caplog, logger)
    assert records
    entries = []
    for record in records:
        assert record.levelno == logging.WARNING
        message = record.getMessage()
        assert MARK not in message
        entry = json.loads(message)
        assert set(entry) == {"event", "stage", "exception", "at"}
        assert (entry["event"], entry["stage"], entry["exception"]) == (
            event, stage, "RuntimeError")
        entries.append(entry)
    return entries


# --- 1. session_identity_cache.invalidate_for_target_change -------------------------


def test_invalidate_for_target_change_bump_failure_logs_and_keeps_local_invalidation(
    monkeypatch, caplog,
):
    events = []

    def spy_everywhere(**kwargs):
        events.append(("everywhere", kwargs))

    monkeypatch.setattr(session_identity_cache, "invalidate_everywhere", spy_everywhere)
    import app.member_grade_access as member_grade_access

    monkeypatch.setattr(
        member_grade_access, "invalidate_pc_tool_limits",
        lambda user_id: events.append(("limits", user_id)),
    )

    class BrokenStore:
        def __init__(self, db):
            self.db = db

        async def bump(self, scope):
            events.append(("bump", scope))
            raise RuntimeError(MARK)

    monkeypatch.setattr(
        worker_cache_generation, "D1WorkerCacheGenerationStore", BrokenStore)
    with caplog.at_level(
        logging.WARNING, logger=session_identity_cache._log.name,
    ):
        result = asyncio.run(
            session_identity_cache.invalidate_for_target_change(object(), USER_ID))
    assert result is None
    assert ("everywhere", {"user_id": USER_ID}) in events
    assert ("limits", USER_ID) in events
    entry = _only_entry(
        caplog, session_identity_cache._log,
        event="session_identity_cache",
        stage="invalidate_for_target_change_bump",
    )
    assert entry["at"].endswith(":bump")


def test_invalidate_for_target_change_normal_bump_stays_silent(monkeypatch, caplog):
    events = []

    monkeypatch.setattr(
        session_identity_cache, "invalidate_everywhere",
        lambda **kwargs: events.append(("everywhere", kwargs)),
    )
    import app.member_grade_access as member_grade_access

    monkeypatch.setattr(
        member_grade_access, "invalidate_pc_tool_limits",
        lambda user_id: events.append(("limits", user_id)),
    )

    class OkStore:
        def __init__(self, db):
            self.db = db

        async def bump(self, scope):
            events.append(("bump", scope))
            return True

    monkeypatch.setattr(
        worker_cache_generation, "D1WorkerCacheGenerationStore", OkStore)
    with caplog.at_level(
        logging.WARNING, logger=session_identity_cache._log.name,
    ):
        asyncio.run(
            session_identity_cache.invalidate_for_target_change(object(), USER_ID))
    assert ("bump", worker_cache_generation.IDENTITY_AUTH_SESSION) in events
    assert _records(caplog, session_identity_cache._log) == []


# --- 2. account_object_cleanup.delete_account_objects -------------------------------


class _ObjectBucket:
    def __init__(self, *, failing=()):
        self.failing = set(failing)
        self.attempts = []
        self.deleted = []

    def delete(self, key):
        self.attempts.append(key)
        if key in self.failing:
            raise RuntimeError(MARK)
        self.deleted.append(key)


class _PendingStatement:
    def __init__(self, conn, sql, params=()):
        self.conn, self.sql, self.params = conn, sql, params

    def bind(self, *params):
        return _PendingStatement(self.conn, self.sql, params)

    async def first(self):
        row = self.conn.execute(self.sql, self.params).fetchone()
        return dict(row) if row else None

    async def run(self):
        cursor = self.conn.execute(self.sql, self.params)
        return SimpleNamespace(
            results=[dict(row) for row in cursor.fetchall()],
            meta={"changes": cursor.rowcount},
        )


class _PendingDb:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(
            """
            CREATE TABLE account_deletion_cleanup_pending (
              item_id TEXT PRIMARY KEY,
              kind TEXT NOT NULL,
              target TEXT NOT NULL,
              created_at TEXT NOT NULL,
              attempts INTEGER NOT NULL DEFAULT 0,
              last_attempt_at TEXT
            );
            """
        )

    def prepare(self, sql):
        return _PendingStatement(self.conn, sql)


def test_delete_account_objects_failure_logs_and_hands_key_to_pending_retry(caplog):
    db = _PendingDb()
    bucket = _ObjectBucket(failing={"workspace/private/bad-object"})
    keys = ["workspace/private/good-object", "workspace/private/bad-object"]
    with caplog.at_level(logging.WARNING, logger=account_object_cleanup._LOG.name):
        deleted = asyncio.run(account_object_cleanup.delete_account_objects(
            bucket, keys, db=db, now="2026-12-19T00:00:00Z"))

    assert deleted == 1
    assert bucket.deleted == ["workspace/private/good-object"]
    entry = _only_entry(
        caplog, account_object_cleanup._LOG,
        event="account_object_cleanup", stage="delete_account_object",
    )
    assert entry["at"].endswith(":delete")

    rows = db.conn.execute(
        "SELECT item_id, kind, target, attempts"
        " FROM account_deletion_cleanup_pending"
    ).fetchall()
    assert len(rows) == 1
    pending = dict(rows[0])
    assert pending == {
        "item_id": item_id("r2_key", "workspace/private/bad-object"),
        "kind": "r2_key",
        "target": "workspace/private/bad-object",
        "attempts": 0,
    }

    retry_bucket = _ObjectBucket()
    outcome = asyncio.run(drain_cleanup(
        db, CleanupPorts(bucket=retry_bucket),
        item_ids=[pending["item_id"]],
    ))
    assert outcome["pending"] == 0 and outcome["done"] == 1
    assert retry_bucket.deleted == ["workspace/private/bad-object"]


def test_delete_account_objects_normal_path_is_silent_and_queues_nothing(caplog):
    db = _PendingDb()
    bucket = _ObjectBucket()
    with caplog.at_level(logging.WARNING, logger=account_object_cleanup._LOG.name):
        deleted = asyncio.run(account_object_cleanup.delete_account_objects(
            bucket, ["workspace/private/one", "workspace/private/two"], db=db))
    assert deleted == 2
    assert bucket.deleted == ["workspace/private/one", "workspace/private/two"]
    assert _records(caplog, account_object_cleanup._LOG) == []
    assert db.conn.execute(
        "SELECT COUNT(*) AS n FROM account_deletion_cleanup_pending"
    ).fetchone()["n"] == 0


# --- 3. auth_routes._revoke_canonical_session cache invalidation retry --------------


def _change_app_without_authority(db):
    settings = password_settings()
    app = create_app(
        settings=settings,
        history_store=D1HistoryStore(db),
        control_plane_identity_authority=None,
    )
    return app, settings


def _change_token(settings, user_id):
    return create_session_token(settings, user_id, canonical_session_id=SID)


def _change_request(app, settings, token):
    return change_call(
        app, settings, "POST", "/api/auth/password/change", token=token,
        body={"current_password": CURRENT_PASSWORD, "new_password": NEW_PASSWORD},
    )


def _password_hash(db, user_id):
    return db.conn.execute(
        "SELECT password_hash FROM password_credentials WHERE user_id=?",
        (user_id,),
    ).fetchone()[0]


def test_revoke_canonical_cache_failure_retries_once_then_succeeds(monkeypatch, caplog):
    db, ids = seed_change_db()
    before = _password_hash(db, ids["member"])
    app, settings = _change_app_without_authority(db)
    calls = []

    async def fail_once(request, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise RuntimeError(MARK)
        return None

    monkeypatch.setattr(auth_validation_cache, "invalidate_auth_cache", fail_once)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        response = _change_request(
            app, settings, _change_token(settings, ids["member"]))
    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert len(calls) == 2
    assert _password_hash(db, ids["member"]) != before
    entry = _only_entry(
        caplog, auth_routes._LOG,
        event="auth_routes",
        stage="revoke_canonical_session_cache_invalidate",
    )
    assert entry["at"].endswith(":fail_once")


def test_revoke_canonical_cache_retry_also_fails_answers_503(monkeypatch, caplog):
    db, ids = seed_change_db()
    before = _password_hash(db, ids["member"])
    app, settings = _change_app_without_authority(db)
    calls = []

    async def always_fail(request, **kwargs):
        calls.append(kwargs)
        raise RuntimeError(MARK)

    monkeypatch.setattr(auth_validation_cache, "invalidate_auth_cache", always_fail)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        response = _change_request(
            app, settings, _change_token(settings, ids["member"]))
    assert response.status_code == 503
    body = response.json()
    assert body["error"]["code"] == "session_revocation_failed"
    assert "잠시 후 다시 시도" in body["error"]["message"]
    assert len(calls) == 2
    assert _password_hash(db, ids["member"]) == before
    entries = _entries(
        caplog, auth_routes._LOG, event="auth_routes",
        stage="revoke_canonical_session_cache_invalidate",
    )
    assert len(entries) == 2


def test_revoke_canonical_cache_normal_first_attempt_succeeds_silently(monkeypatch, caplog):
    db, ids = seed_change_db()
    app, settings = _change_app_without_authority(db)
    calls = []

    async def ok(request, **kwargs):
        calls.append(kwargs)
        return None

    monkeypatch.setattr(auth_validation_cache, "invalidate_auth_cache", ok)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        response = _change_request(
            app, settings, _change_token(settings, ids["member"]))
    assert response.status_code == 200
    assert len(calls) == 1
    assert _records(caplog, auth_routes._LOG) == []


# --- 4. auth_routes._revoke_canonical_session denylist recording --------------------


class _RevokeAuthority:
    def __init__(self):
        self.revoked = []

    async def revoke_auth_session(self, *, product_id, session_id):
        self.revoked.append((product_id, session_id))
        return None


def _revoke_request(authority):
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(
            settings=SimpleNamespace(session_secret="fixture-not-a-real-secret"),
            control_plane_identity_authority=authority,
        )),
        cookies={"padiem_session": "fixture-cookie"},
    )


def _prepare_revoke(monkeypatch):
    async def no_cache(*args, **kwargs):
        return None

    monkeypatch.setattr(auth_validation_cache, "invalidate_auth_cache", no_cache)
    monkeypatch.setattr(pc_scope_cache, "invalidate_owner_scope", lambda user_id: None)
    monkeypatch.setattr(
        auth_routes, "decode_session_claims",
        lambda _settings, _raw: SimpleNamespace(
            user_id=USER_ID, canonical_session_id=SID),
    )
    authority = _RevokeAuthority()
    return authority, _revoke_request(authority)


def test_revoke_canonical_session_denylist_failure_logs_and_returns_success(
    monkeypatch, caplog,
):
    authority, request = _prepare_revoke(monkeypatch)

    def broken(*args, **kwargs):
        raise RuntimeError(MARK)

    monkeypatch.setattr(auth_shadow_verify, "record_denylist", broken)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        result = asyncio.run(auth_routes._revoke_canonical_session(request))
    assert result is None
    assert authority.revoked[-1][1] == SID
    entry = _only_entry(
        caplog, auth_routes._LOG,
        event="auth_routes",
        stage="revoke_canonical_session_record_denylist",
    )
    assert entry["at"].endswith(":broken")


def test_revoke_canonical_session_denylist_normal_path_stays_silent(monkeypatch, caplog):
    authority, request = _prepare_revoke(monkeypatch)
    calls = []

    def record(session_id, account_id):
        calls.append(("sid", session_id, account_id))

    def record_cookie(cookies):
        calls.append(("cookies", sorted(cookies)))

    monkeypatch.setattr(auth_shadow_verify, "record_denylist", record)
    monkeypatch.setattr(
        auth_shadow_verify, "record_denylist_from_access_cookie", record_cookie)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        result = asyncio.run(auth_routes._revoke_canonical_session(request))
    assert result is None
    assert authority.revoked[-1][1] == SID
    assert calls == [("sid", SID, None), ("cookies", ["padiem_session"])]
    assert _records(caplog, auth_routes._LOG) == []


# --- 5. mcp_oauth.switch_account shared-cookie cleanup ------------------------------


def _switch_settings():
    return Settings.from_values(
        runtime_mode="mock",
        auth_mode="password",
        public_base_url=SWITCH_BASE,
        session_secret="fixture-not-a-real-switch-secret-000000",
        session_max_age_seconds=3600,
    )


def _switch_request(authority=None):
    query = urlencode({"next": SWITCH_TARGET}).encode()
    headers = [
        (b"origin", SWITCH_BASE.encode()),
        (b"cookie", b"padiem_session=fixture-cookie"),
    ]
    app = SimpleNamespace(state=SimpleNamespace(
        settings=_switch_settings(),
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


def _set_cookies(response):
    return [
        value.decode("latin-1") for name, value in response.raw_headers
        if name.lower() == b"set-cookie"
    ]


def _deletes_cookie(response, name):
    return any(
        header.startswith(name + "=") and "Max-Age=0" in header
        for header in _set_cookies(response)
    )


def _assert_all_switch_cookies_deleted(response):
    for name in (
        SESSION_COOKIE,
        shared_login_flow.ACCESS_COOKIE,
        shared_login_flow.REFRESH_COOKIE,
        shared_login_flow.MARKER_COOKIE,
    ):
        assert _deletes_cookie(response, name), (name, _set_cookies(response))


def test_switch_account_clear_shared_cookies_failure_logs_and_keeps_delete_headers(
    monkeypatch, caplog,
):
    async def revoked(request, *, confirm_generation=False):
        return None

    monkeypatch.setattr(auth_routes, "_revoke_canonical_session", revoked)

    def broken(response):
        response.delete_cookie(
            shared_login_flow.ACCESS_COOKIE, path="/", secure=True,
            httponly=True, samesite="lax")
        raise RuntimeError(MARK)

    monkeypatch.setattr(shared_login_flow, "clear_shared_cookies", broken)
    with caplog.at_level(logging.WARNING, logger=mcp_oauth._LOG.name):
        response = asyncio.run(mcp_oauth.switch_account(_switch_request()))
    assert response.status_code == 302
    assert response.headers["location"] == SWITCH_TARGET
    _assert_all_switch_cookies_deleted(response)
    entry = _only_entry(
        caplog, mcp_oauth._LOG,
        event="mcp_oauth", stage="switch_account_clear_shared_cookies",
    )
    assert entry["at"].endswith(":broken")


def test_switch_account_clear_cookie_failure_still_deletes_headers_on_503(
    monkeypatch, caplog,
):
    async def failed(request, *, confirm_generation=False):
        return "session_revocation_failed"

    monkeypatch.setattr(auth_routes, "_revoke_canonical_session", failed)

    def broken(response):
        raise RuntimeError(MARK)

    monkeypatch.setattr(shared_login_flow, "clear_shared_cookies", broken)
    with caplog.at_level(logging.WARNING, logger=mcp_oauth._LOG.name):
        response = asyncio.run(mcp_oauth.switch_account(_switch_request()))
    assert response.status_code == 503
    assert json.loads(response.body)["error"]["code"] == "session_revocation_failed"
    assert "잠시 후 다시 시도" in json.loads(response.body)["error"]["message"]
    _assert_all_switch_cookies_deleted(response)
    _only_entry(
        caplog, mcp_oauth._LOG,
        event="mcp_oauth", stage="switch_account_clear_shared_cookies",
    )


def test_switch_account_clear_shared_cookies_normal_path_is_silent(
    monkeypatch, caplog,
):
    async def revoked(request, *, confirm_generation=False):
        return None

    monkeypatch.setattr(auth_routes, "_revoke_canonical_session", revoked)
    with caplog.at_level(logging.WARNING, logger=mcp_oauth._LOG.name):
        response = asyncio.run(mcp_oauth.switch_account(_switch_request()))
    assert response.status_code == 302
    assert response.headers["location"] == SWITCH_TARGET
    _assert_all_switch_cookies_deleted(response)
    assert _records(caplog, mcp_oauth._LOG) == []
