"""글로벌 클래스룸 서버-서버 의견 수신: 서명, 한 행 중복, 충돌, null 표시, 13자리 번호."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import secrets
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from app.auth import SESSION_COOKIE, create_session_token
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.site_feedback_routes import admin_site_feedback, site_feedback_ingest
from app.site_feedback_store import D1SiteFeedbackStore, SITE_KEYS
from _support.feedback_store import database

BASE = "https://chat.example.test"
SESSION_SECRET = secrets.token_urlsafe(32)
CLASSROOM_KEY = secrets.token_urlsafe(32)
LOVETREE_KEY = secrets.token_urlsafe(32)
NOW_MS = 1_700_000_000_000
ADMIN = "usr_" + "b" * 32


def settings(**over):
    values = dict(auth_mode="password", public_base_url=BASE, session_secret=SESSION_SECRET,
                  site_feedback_secret_classroom=CLASSROOM_KEY,
                  site_feedback_secret_lovetree=LOVETREE_KEY)
    values.update(over)
    return Settings(**values)


def classroom_payload(feedback_id=101, **over):
    value = {
        "event": "new", "feedbackId": feedback_id, "body": "classroom-body",
        "status": "received", "append": None, "isAiCustomer": None,
        "accountSubjectId": "acct-classroom-1", "category": "feature",
        "title": "classroom-title", "createdAt": "2026-11-22T10:00:00.000Z",
    }
    value.update(over)
    return value


def classroom_request(store, payload_value, *, secret=CLASSROOM_KEY, site="classroom",
                      timestamp_ms=NOW_MS, settings_value=None, headers_extra=(), raw=None):
    raw = raw if raw is not None else json.dumps(payload_value, ensure_ascii=False,
                                                 separators=(",", ":")).encode("utf-8")
    message = str(timestamp_ms).encode() + b"\n" + site.encode() + b"\n" + raw
    signature = "sha256=" + hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    headers = [
        (b"content-type", b"application/json"),
        (b"x-site-feedback-site", site.encode()),
        (b"x-site-feedback-timestamp", str(timestamp_ms).encode()),
        (b"x-site-feedback-signature", signature.encode()),
        *headers_extra,
    ]

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    state = SimpleNamespace(settings=settings_value or settings(), site_feedback_store=store)
    return Request({"type": "http", "method": "POST", "path": "/api/site-feedback/ingest",
                    "query_string": b"", "headers": headers,
                    "app": SimpleNamespace(state=state), "path_params": {},
                    "client": ("203.0.113.9", 12345)}, receive)


def lovetree_request(store, payload_value, *, secret=LOVETREE_KEY, timestamp_ms=NOW_MS,
                     settings_value=None):
    raw = json.dumps(payload_value, ensure_ascii=False, separators=(",", ":")).encode()
    message = str(timestamp_ms).encode() + b"\nlovetree\n" + raw
    signature = "sha256=" + hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    headers = [
        (b"content-type", b"application/json"),
        (b"x-lt-site", b"lovetree"),
        (b"x-lt-timestamp", str(timestamp_ms).encode()),
        (b"x-lt-signature", signature.encode()),
    ]

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    state = SimpleNamespace(settings=settings_value or settings(), site_feedback_store=store)
    return Request({"type": "http", "method": "POST", "path": "/api/site-feedback/ingest",
                    "query_string": b"", "headers": headers,
                    "app": SimpleNamespace(state=state), "path_params": {},
                    "client": ("203.0.113.9", 12345)}, receive)


def body(response):
    return json.loads(response.body)


class AdminAuthority:
    async def is_global_model_admin(self, *, user_id):
        return user_id == ADMIN


def admin_request(store, *, query="", settings_value=None):
    token = create_session_token(settings_value or settings(), ADMIN, canonical_session_id="session_test_a")
    headers = [(b"cookie", (SESSION_COOKIE + "=" + token).encode())]

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    state = SimpleNamespace(settings=settings_value or settings(), history_store=object(),
                            site_feedback_store=store, central_model_admin_authorizer=AdminAuthority())
    return Request({"type": "http", "method": "GET", "path": "/api/admin/site-feedback",
                    "query_string": query.encode(), "headers": headers,
                    "app": SimpleNamespace(state=state), "path_params": {},
                    "client": ("203.0.113.9", 12345)}, receive)


def run_async(coro):
    return asyncio.run(coro)


def test_classroom_new_duplicate_conflict_and_null_label(monkeypatch):
    async def scenario():
        db, _ = database(full=True)
        try:
            store = D1SiteFeedbackStore(SqliteD1(db))
            monkeypatch.setattr("app.site_feedback_routes._now_ms", lambda: NOW_MS)
            monkeypatch.setattr("app.site_feedback_routes._now_iso", lambda: "2026-11-22T13:00:00Z")
            assert "classroom" in SITE_KEYS

            created = await site_feedback_ingest(classroom_request(store, classroom_payload()))
            assert created.status_code == 201, created.body
            item = body(created)["feedback"]
            assert item["site"] == "classroom" and item["sender_label"] == "구분 모름"
            assert item["external_feedback_id"] == "101"
            assert item["external_is_ai_customer"] is None

            duplicate = await site_feedback_ingest(
                classroom_request(store, classroom_payload(), timestamp_ms=NOW_MS + 1000))
            assert duplicate.status_code == 200 and body(duplicate)["duplicate"] is True

            conflict = await site_feedback_ingest(
                classroom_request(store, classroom_payload(body="changed-body"),
                                  timestamp_ms=NOW_MS + 2000))
            assert conflict.status_code == 409
            assert body(conflict)["error"]["code"] == "feedback_conflict"
            still = await store.get_record(item["id"])
            assert still.body == "classroom-body"

            human = await site_feedback_ingest(classroom_request(
                store, classroom_payload(102, isAiCustomer=False), timestamp_ms=NOW_MS + 3000))
            assert human.status_code == 201
            assert body(human)["feedback"]["sender_label"] == "사람 고객"

            thirteen = await site_feedback_ingest(classroom_request(
                store, classroom_payload(1234567890123, isAiCustomer=True),
                timestamp_ms=NOW_MS + 4000))
            assert thirteen.status_code == 201
            assert body(thirteen)["feedback"]["external_feedback_id"] == "1234567890123"
            assert body(thirteen)["feedback"]["sender_label"] == "AI 고객"

            listed = await admin_site_feedback(admin_request(store))
            assert listed.status_code == 200
            assert "classroom" in body(listed)["sites"]
            filtered = await admin_site_feedback(admin_request(store, query="site=classroom"))
            assert filtered.status_code == 200
            assert len(body(filtered)["feedback"]) == 3
            assert all(row["site"] == "classroom" for row in body(filtered)["feedback"])
        finally:
            db.close()
    run_async(scenario())


def test_classroom_same_request_at_once_stores_one_row(monkeypatch):
    async def scenario():
        db, _ = database(full=True)
        try:
            store = D1SiteFeedbackStore(SqliteD1(db))
            monkeypatch.setattr("app.site_feedback_routes._now_ms", lambda: NOW_MS)
            monkeypatch.setattr("app.site_feedback_routes._now_iso", lambda: "2026-11-22T13:00:00Z")
            first, second = await asyncio.gather(
                site_feedback_ingest(classroom_request(store, classroom_payload(700))),
                site_feedback_ingest(classroom_request(store, classroom_payload(700))),
            )
            assert sorted([first.status_code, second.status_code]) == [200, 201]
            rows, _ = await store.list_entries(site="classroom")
            assert len(rows) == 1 and rows[0].external_feedback_id == "700"
        finally:
            db.close()
    run_async(scenario())


def test_classroom_refusals_and_key_separation(monkeypatch):
    async def scenario():
        db, _ = database(full=True)
        try:
            store = D1SiteFeedbackStore(SqliteD1(db))
            monkeypatch.setattr("app.site_feedback_routes._now_ms", lambda: NOW_MS)
            monkeypatch.setattr("app.site_feedback_routes._now_iso", lambda: "2026-11-22T13:00:00Z")

            wrong = await site_feedback_ingest(classroom_request(
                store, classroom_payload(201), secret=LOVETREE_KEY))
            assert wrong.status_code == 401
            old = await site_feedback_ingest(classroom_request(
                store, classroom_payload(202), timestamp_ms=NOW_MS - 6 * 60 * 1000))
            assert old.status_code == 401
            unknown = await site_feedback_ingest(classroom_request(
                store, classroom_payload(203), site="other-site"))
            assert unknown.status_code == 400
            missing = classroom_payload(204)
            missing.pop("title")
            assert (await site_feedback_ingest(classroom_request(store, missing))).status_code == 400
            extra = classroom_payload(205, accountName="x")
            assert (await site_feedback_ingest(classroom_request(store, extra))).status_code == 400

            only_lovetree = settings(site_feedback_secret_classroom=None)
            no_key = await site_feedback_ingest(classroom_request(
                store, classroom_payload(206), settings_value=only_lovetree))
            assert no_key.status_code == 503
            lovetree_payload = {
                "event": "new", "feedbackId": 301, "body": "lovetree-body",
                "status": "received", "append": None, "isAiCustomer": True,
                "accountSubjectId": "subj-lt", "category": "bug",
                "title": "lt", "createdAt": "2026-11-22T10:00:00.000Z",
            }
            lt_ok = await site_feedback_ingest(lovetree_request(
                store, lovetree_payload, settings_value=only_lovetree))
            assert lt_ok.status_code == 201
            lt_wrong = await site_feedback_ingest(lovetree_request(
                store, {**lovetree_payload, "feedbackId": 302}, secret=CLASSROOM_KEY))
            assert lt_wrong.status_code == 401
        finally:
            db.close()
    run_async(scenario())
