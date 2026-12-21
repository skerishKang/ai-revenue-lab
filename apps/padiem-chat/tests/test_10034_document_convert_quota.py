"""#10034 — a failed document conversion keeps the user's conversion allowance.

The page-count precheck swallows a read failure and leaves the conversion to fail
later; the allowance had already been taken by then. These tests pin the log line
for the swallowed error and the one-time refund on failed conversions, while a
successful conversion still takes exactly one unit.
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import sqlite3
import threading
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest

from app.auth import SESSION_COOKIE, create_session_token
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.dispatch_quota import DispatchAwareUsageCounterStore
from app.main import create_app
from app.usage_gate import (
    CONVERSION_BUCKET_TYPE,
    D1UsageCounterStore,
    InMemoryUsageCounterStore,
    UsageGate,
)

from _support.document_convert_routes import (
    BASE,
    OWNER,
    FakeD1,
    MemoryR2,
    SESSION_SECRET,
    StubHistory,
    open_job,
    pdf_bytes,
    upload,
    wait_item_terminal,
)
from _support import pdfmd_failures_source as sheets

SECRET = "fixture-secret-message-must-not-be-logged"
QUOTA_SALT = "quota-salt-not-a-real-secret-0000000000000000"
LIMITS = {"free": 2, "plus": 2, "pro": 2, "max": 2, "admin": 2}
PAGES = {"free": 1, "plus": 1, "pro": 1, "max": 1, "admin": 1}
FIXED_NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _allow_new_work(monkeypatch):
    from app import document_convert_routes

    monkeypatch.setattr(document_convert_routes, "PDFMD_NEW_WORK_DISABLED", False)


class _MemberStore:
    async def is_google_admin(self, user_id):
        return False

    async def runtime_access(self, user_id):
        return {"status": "approved", "tier": "FREE"}


class _RefundableStore(InMemoryUsageCounterStore):
    def __init__(self):
        super().__init__()
        self.refund_calls = 0

    async def _refund(self, **kwargs):
        self.refund_calls += 1
        await super()._refund(**kwargs)


def _settings() -> Settings:
    return Settings.from_values(
        runtime_mode="b14",
        auth_mode="google",
        public_base_url=BASE,
        google_client_id="phase10034.apps.googleusercontent.com",
        google_client_secret="unit-secret",
        session_secret=SESSION_SECRET,
        b14_base_url="https://b14.example.test",
        quota_salt=QUOTA_SALT,
        conversion_daily_limits=LIMITS,
        conversion_max_pages=PAGES,
    )


async def _client(store):
    cfg = _settings()
    app = create_app(
        cfg, history_store=StubHistory(), d1_binding=FakeD1(), usage_store=store,
    )
    app.state.b66_member_admin_store = _MemberStore()

    r2 = MemoryR2()
    app.state.workspace_document_store = SimpleNamespace(r2_bucket=r2)
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=BASE, follow_redirects=True,
        headers={"Origin": BASE},
    )
    profile = SimpleNamespace(id=OWNER, email=f"{OWNER}@example.test")
    client.cookies.set(
        SESSION_COOKIE,
        create_session_token(cfg, profile.id, canonical_session_id="session_test_a"),
        domain="chat.example.test", path="/",
    )
    return client, app, r2


def _conversion_count(store) -> int:
    return sum(
        count for key, count in store.counts.items() if key[2] == CONVERSION_BUCKET_TYPE
    )


def _log_entries(caplog, module):
    return [record for record in caplog.records if record.name == module.__name__]


def _fields(record):
    message = record.getMessage()
    assert SECRET not in message
    entry = json.loads(message)
    assert set(entry) == {"event", "stage", "exception", "at"}
    return entry


async def _wait_for(check, timeout: float = 5.0) -> None:
    deadline = asyncio.get_event_loop().time() + timeout
    while not check():
        assert asyncio.get_event_loop().time() < deadline, "refund did not settle"
        await asyncio.sleep(0.01)


async def _wait_background_settled() -> None:
    from app import document_convert_routes as routes

    await _wait_for(lambda: not routes._BACKGROUND_RUNS, timeout=2.0)


async def test_page_limit_read_error_logs_once_and_returns_false(caplog, monkeypatch):
    from app import document_convert_routes as routes

    async def broken_r2(bucket, method, *args, **kwargs):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(routes, "_r2_call", broken_r2)
    item = SimpleNamespace(original_key="documents/owner/two.pdf", name="two.pdf")
    with caplog.at_level(logging.WARNING, logger=routes.__name__):
        result = await routes._exceeds_page_limit(object(), item, 1)
    assert result is False
    entries = _log_entries(caplog, routes)
    assert len(entries) == 1
    entry = _fields(entries[0])
    assert (entry["event"], entry["stage"], entry["exception"]) == (
        "document_convert_routes", "exceeds_page_limit", "RuntimeError",
    )
    assert entry["at"].endswith(":broken_r2")


@pytest.mark.asyncio
async def test_page_limit_normal_reads_log_nothing(caplog):
    from app import document_convert_routes as routes

    r2 = MemoryR2()
    await r2.put("documents/owner/two.pdf", pdf_bytes(texts=["one", "two"]))
    item = SimpleNamespace(original_key="documents/owner/two.pdf", name="two.pdf")
    with caplog.at_level(logging.WARNING, logger=routes.__name__):
        assert await routes._exceeds_page_limit(r2, item, 2) is False
        assert await routes._exceeds_page_limit(r2, item, 1) is True
    assert _log_entries(caplog, routes) == []


@pytest.mark.asyncio
async def test_failed_conversion_refunds_quota_once_and_logs_the_read_error(caplog, monkeypatch):
    from app import document_convert_routes as routes

    store = _RefundableStore()
    wrapped = DispatchAwareUsageCounterStore(store)

    def broken_page_count(**kwargs):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(routes, "read_pdf_page_count", broken_page_count)
    client, _app, _r2 = await _client(wrapped)
    try:
        job_id = await open_job(client)
        uploaded = await upload(
            client, job_id, pdf_bytes(texts=["one", "two"]), name="two.pdf",
        )
        item_id = uploaded.json()["items"][0]["id"]
        with caplog.at_level(logging.WARNING, logger=routes.__name__):
            started = await client.post(f"/api/document-conversions/items/{item_id}/run")
            assert started.status_code == 202, started.text
            assert started.json()["conversion"] == {
                "daily_limit": 2, "used": 1, "remaining": 1,
            }
            failed = await wait_item_terminal(client, item_id)
            await _wait_for(lambda: store.refund_calls == 1)
            await _wait_background_settled()
        assert failed["status"] == "failed"
        assert failed["error_code"] == "document_page_limit"
        assert _conversion_count(store) == 0
        assert store.refund_calls == 1
        assert store.consume_calls == 1
        entries = _log_entries(caplog, routes)
        assert len(entries) == 1
        entry = _fields(entries[0])
        assert entry["stage"] == "exceeds_page_limit"
        assert entry["exception"] == "RuntimeError"
        assert entry["at"].endswith(":broken_page_count")
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_successful_conversion_keeps_one_deduction_and_duplicate_run_takes_nothing():
    store = _RefundableStore()
    client, _app, _r2 = await _client(store)
    try:
        job_id = await open_job(client)
        uploaded = await upload(
            client, job_id, pdf_bytes(texts=["one"]), name="one.pdf",
        )
        item_id = uploaded.json()["items"][0]["id"]
        started = await client.post(f"/api/document-conversions/items/{item_id}/run")
        assert started.status_code == 202, started.text
        assert started.json()["conversion"] == {
            "daily_limit": 2, "used": 1, "remaining": 1,
        }
        reviewed = await wait_item_terminal(client, item_id)
        await _wait_background_settled()
        assert reviewed["status"] == "reviewed"
        assert _conversion_count(store) == 1
        assert store.refund_calls == 0
        assert store.consume_calls == 1

        again = await client.post(f"/api/document-conversions/items/{item_id}/run")
        assert again.status_code == 200, again.text
        assert again.json()["item"]["status"] == "reviewed"
        assert _conversion_count(store) == 1
        assert store.refund_calls == 0
        assert store.consume_calls == 1
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_duplicate_run_request_while_conversion_fails_charges_and_refunds_once(monkeypatch):
    from app import document_convert_routes as routes

    store = _RefundableStore()
    entered = threading.Event()
    release = threading.Event()

    def held_conversion(*args, **kwargs):
        entered.set()
        release.wait(5)
        raise RuntimeError(SECRET)

    monkeypatch.setattr(routes, "convert_pdf_to_markdown", held_conversion)
    client, _app, _r2 = await _client(DispatchAwareUsageCounterStore(store))
    try:
        job_id = await open_job(client)
        uploaded = await upload(
            client, job_id, pdf_bytes(texts=["one"]), name="one.pdf",
        )
        item_id = uploaded.json()["items"][0]["id"]
        first = await client.post(f"/api/document-conversions/items/{item_id}/run")
        assert first.status_code == 202, first.text
        await _wait_for(entered.is_set, timeout=2.0)
        second = await client.post(f"/api/document-conversions/items/{item_id}/run")
        assert second.status_code == 202, second.text
        assert "conversion" not in second.json()
        release.set()
        failed = await wait_item_terminal(client, item_id)
        assert failed["status"] == "failed"
        assert failed["error_code"] == "convert_failed"
        await _wait_for(lambda: store.refund_calls == 1)
        await _wait_background_settled()
        assert store.consume_calls == 1
        assert store.refund_calls == 1
        assert _conversion_count(store) == 0
    finally:
        release.set()
        await client.aclose()


@pytest.mark.asyncio
async def test_broken_pdf_failure_refunds_quota():
    store = _RefundableStore()
    client, _app, _r2 = await _client(store)
    try:
        job_id = await open_job(client)
        uploaded = await upload(
            client, job_id, b"%PDF-1.4\nnot a readable body\n%%EOF\n", name="bad.pdf",
        )
        assert uploaded.status_code == 201, uploaded.text
        item_id = uploaded.json()["items"][0]["id"]
        started = await client.post(f"/api/document-conversions/items/{item_id}/run")
        assert started.status_code == 202, started.text
        failed = await wait_item_terminal(client, item_id)
        assert failed["status"] == "failed"
        await _wait_for(lambda: store.refund_calls == 1)
        await _wait_background_settled()
        assert _conversion_count(store) == 0
        assert store.refund_calls == 1
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_d1_store_conversion_refund_restores_the_charged_bucket():
    conn = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(sheets.migration("005_live_usage_quota.sql"))
    conn.executescript(sheets.migration("122_live_usage_conversion_bucket.sql"))
    db = SqliteD1(conn, threaded=True, read_workers=0)
    gate = UsageGate(_settings(), D1UsageCounterStore(db), clock=lambda: FIXED_NOW)
    decision = await gate.authorize_conversion(user_id=OWNER, grade="free")
    assert decision.allowed is True
    count = lambda: conn.execute(
        "SELECT request_count FROM live_usage_buckets WHERE bucket_type = 'conversion_day'"
    ).fetchone()[0]
    assert count() == 1
    assert await gate.refund_conversion(decision) is True
    assert count() == 0
    conn.close()


def _encrypted_pdf_bytes() -> bytes:
    pypdf = pytest.importorskip("pypdf")
    reader = pypdf.PdfReader(io.BytesIO(pdf_bytes(texts=["one"])))
    writer = pypdf.PdfWriter()
    writer.append(reader)
    writer.encrypt("pw")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


@pytest.mark.asyncio
async def test_encrypted_pdf_failure_refunds_quota_once():
    store = _RefundableStore()
    wrapped = DispatchAwareUsageCounterStore(store)
    client, _app, _r2 = await _client(wrapped)
    try:
        job_id = await open_job(client)
        uploaded = await upload(client, job_id, _encrypted_pdf_bytes(), name="locked.pdf")
        assert uploaded.status_code == 201, uploaded.text
        item_id = uploaded.json()["items"][0]["id"]
        started = await client.post(f"/api/document-conversions/items/{item_id}/run")
        assert started.status_code == 202, started.text
        assert started.json()["conversion"] == {
            "daily_limit": 2, "used": 1, "remaining": 1,
        }
        failed = await wait_item_terminal(client, item_id)
        assert failed["status"] == "failed"
        assert failed["error_code"] == "pdf_encrypted"
        await _wait_for(lambda: store.refund_calls == 1)
        await _wait_background_settled()
        assert _conversion_count(store) == 0
        assert store.consume_calls == 1
        assert store.refund_calls == 1
    finally:
        await client.aclose()


def test_refund_failure_is_logged_once_and_never_retried(caplog):
    from app import document_convert_routes as routes

    class FailingGate:
        def __init__(self):
            self.calls = 0

        async def refund_conversion(self, decision):
            del decision
            self.calls += 1
            raise RuntimeError(SECRET)

    gate = FailingGate()
    refund = routes._conversion_refund(gate, SimpleNamespace())
    with caplog.at_level(logging.WARNING, logger=routes.__name__):
        assert asyncio.run(refund()) is False
        assert asyncio.run(refund()) is False
    assert gate.calls == 1
    entries = _log_entries(caplog, routes)
    assert len(entries) == 1
    entry = _fields(entries[0])
    assert (entry["event"], entry["stage"], entry["exception"]) == (
        "document_convert_routes", "refund_conversion", "RuntimeError",
    )


def test_a_refund_that_is_not_applied_is_logged(caplog):
    from app import document_convert_routes as routes

    class RefusingGate:
        def __init__(self):
            self.calls = 0

        async def refund_conversion(self, decision):
            del decision
            self.calls += 1
            return False

    gate = RefusingGate()
    refund = routes._conversion_refund(gate, SimpleNamespace())
    with caplog.at_level(logging.WARNING, logger=routes.__name__):
        assert asyncio.run(refund()) is False
    assert gate.calls == 1
    entries = _log_entries(caplog, routes)
    assert len(entries) == 1
    entry = _fields(entries[0])
    assert (entry["event"], entry["stage"], entry["exception"]) == (
        "document_convert_routes", "refund_conversion", "_ConversionRefundNotApplied",
    )


@pytest.mark.asyncio
async def test_start_failure_after_charge_refunds_and_marks_the_item_failed(monkeypatch, caplog):
    from app import document_convert_routes as routes

    store = _RefundableStore()
    wrapped = DispatchAwareUsageCounterStore(store)

    async def broken_record(*args, **kwargs):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(routes, "record_for_request", broken_record)
    client, _app, _r2 = await _client(wrapped)
    try:
        job_id = await open_job(client)
        uploaded = await upload(client, job_id, pdf_bytes(texts=["one"]), name="one.pdf")
        assert uploaded.status_code == 201, uploaded.text
        item_id = uploaded.json()["items"][0]["id"]
        with caplog.at_level(logging.WARNING, logger=routes.__name__):
            started = await client.post(f"/api/document-conversions/items/{item_id}/run")
        assert started.status_code == 503, started.text
        assert started.json()["item"]["status"] == "failed"
        assert started.json()["item"]["error_code"] == "convert_failed"
        assert _conversion_count(store) == 0
        assert store.consume_calls == 1
        assert store.refund_calls == 1
        entries = _log_entries(caplog, routes)
        assert len(entries) == 1
        entry = _fields(entries[0])
        assert (entry["event"], entry["stage"], entry["exception"]) == (
            "document_convert_routes", "start_conversion", "RuntimeError",
        )
        await _wait_background_settled()
    finally:
        await client.aclose()
