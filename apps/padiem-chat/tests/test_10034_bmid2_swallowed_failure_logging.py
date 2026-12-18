"""#10034 묶음 B 뒤 8곳: swallowed failures keep answers and log one line."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import datetime, timezone
from types import SimpleNamespace

from app import (
    chat_failed_turn,
    claw_general_conversation,
    claw_web_quote_artifact_publisher,
    ops_alert_delivery,
    pc_presence_instant,
)
from _support.claw_general_modules import patch_bound

SECRET = "sk-secret-message-body-never-logged"
UID = "usr_" + "a" * 32
DEVICE = "node//memberpc@Dd2cdFixture"
NOW = datetime.now(timezone.utc)


def _records(caplog, logger):
    return [r for r in caplog.records if r.name == logger.__name__]


def _only_entry(caplog, logger, *, stage, exception):
    records = _records(caplog, logger)
    assert len(records) == 1
    message = records[0].getMessage()
    assert SECRET not in message
    entry = json.loads(message)
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert (entry["event"], entry["stage"], entry["exception"]) == (
        logger.__name__.rsplit(".", 1)[-1], stage, exception)
    assert entry["at"]
    return entry


async def _sleep(_seconds):
    return None


# --- pc_presence_instant: _load (lines 92, 94) -------------------------------


class _PresenceLoad:
    def __init__(self, *, error=None, row=None, only_positional=False):
        self.error = error
        self.row = row
        self.only_positional = only_positional

    async def load(self, *args, **kwargs):
        if self.only_positional and kwargs:
            raise TypeError("keyword unsupported")
        if self.error is not None:
            raise self.error
        return self.row


def test_presence_load_named_error_returns_none_and_logs(caplog):
    state = SimpleNamespace(mesh_device_presence_store=_PresenceLoad(
        error=RuntimeError(SECRET)))
    with caplog.at_level(logging.WARNING, logger=pc_presence_instant.__name__):
        assert asyncio.run(pc_presence_instant._load(state, DEVICE)) is None
    _only_entry(caplog, pc_presence_instant, stage="load", exception="RuntimeError")


def test_presence_load_positional_fallback_error_returns_none_and_logs(caplog):
    state = SimpleNamespace(mesh_device_presence_store=_PresenceLoad(
        error=RuntimeError(SECRET), only_positional=True))
    with caplog.at_level(logging.WARNING, logger=pc_presence_instant.__name__):
        assert asyncio.run(pc_presence_instant._load(state, DEVICE)) is None
    _only_entry(caplog, pc_presence_instant, stage="load", exception="RuntimeError")


def test_presence_load_normal_read_returns_row_without_log(caplog):
    row = {"source": "mesh", "connected": True}
    state = SimpleNamespace(mesh_device_presence_store=_PresenceLoad(row=row))
    with caplog.at_level(logging.WARNING, logger=pc_presence_instant.__name__):
        assert asyncio.run(pc_presence_instant._load(state, DEVICE)) is row
    assert not _records(caplog, pc_presence_instant)


# --- pc_presence_instant: _confirm (lines 117, 124) --------------------------


class _DriveConfirm:
    def __init__(self, *, ask=None, reader=None):
        self.ask_error = ask
        self.reader_error = reader
        self.stored = {"received_at": NOW.isoformat()}

    async def request_helper_refresh(self, *, device_id, **_extra):
        if self.ask_error is not None:
            raise self.ask_error
        return "fresh"

    async def load_helper_ready(self, *, device_id, include_versions=False):
        if self.reader_error is not None:
            raise self.reader_error
        return self.stored


def _confirm(drive):
    state = SimpleNamespace(mesh_device_drive_store=drive)
    return asyncio.run(pc_presence_instant._confirm(
        state, DEVICE, now=NOW, budget_seconds=1.0,
        sleep=_sleep, monotonic=lambda: 100.0,
    ))


def test_presence_confirm_ask_error_returns_false_and_logs(caplog):
    drive = _DriveConfirm(ask=RuntimeError(SECRET))
    with caplog.at_level(logging.WARNING, logger=pc_presence_instant.__name__):
        assert _confirm(drive) is False
    _only_entry(
        caplog, pc_presence_instant, stage="confirm_ask", exception="RuntimeError")


def test_presence_confirm_reader_error_returns_false_and_logs(caplog):
    drive = _DriveConfirm(reader=RuntimeError(SECRET))
    with caplog.at_level(logging.WARNING, logger=pc_presence_instant.__name__):
        assert _confirm(drive) is False
    _only_entry(
        caplog, pc_presence_instant, stage="confirm_reader", exception="RuntimeError")


def test_presence_confirm_normal_fresh_read_is_true_without_log(caplog):
    with caplog.at_level(logging.WARNING, logger=pc_presence_instant.__name__):
        assert _confirm(_DriveConfirm()) is True
    assert not _records(caplog, pc_presence_instant)


# --- claw_web_quote_artifact_publisher (line 124) ----------------------------


def _quote_args():
    body = b"trusted-synthetic-xlsx-output"
    sha = hashlib.sha256(body).hexdigest()
    revision = {
        "source_document_id": "doc_" + "a" * 32,
        "workcopy_document_id": "doc_" + "b" * 32,
        "revision_document_id": "doc_" + "c" * 32,
        "revision_sha256": sha,
        "revised_xlsx_created": True,
        "original_overwritten": False,
    }
    return body, revision


class _QuoteHistory:
    def __init__(self, *, error=None, run=None):
        self.error = error
        self.run = run

    async def get_claw_run(self, owner_id, run_id):
        if self.error is not None:
            raise self.error
        return self.run

    async def verify_owner_conversation_artifacts(self, user_id, conversation_id):
        return True

    async def update_claw_run_status(self, owner_id, run_id, status, summary):
        return True

    async def register_owner_conversation_artifact(self, **kwargs):
        return True


class _QuoteDocuments:
    async def get_for_tenant(self, **kwargs):
        return None


def _publish_quote(history):
    body, revision = _quote_args()
    return asyncio.run(
        claw_web_quote_artifact_publisher.register_completed_web_quote_revision(
            history=history, documents=_QuoteDocuments(),
            owner_id=UID, workspace_id="ws_1", run_id="claw_" + "d" * 32,
            revision=revision, trusted_revised_bytes=body,
        ))


def test_quote_publisher_error_returns_false_and_logs(caplog):
    history = _QuoteHistory(error=RuntimeError(SECRET))
    with caplog.at_level(
            logging.WARNING, logger=claw_web_quote_artifact_publisher.__name__):
        assert _publish_quote(history) is False
    _only_entry(
        caplog, claw_web_quote_artifact_publisher,
        stage="register_revision", exception="RuntimeError")


def test_quote_publisher_absent_run_returns_false_without_log(caplog):
    history = _QuoteHistory(run=None)
    with caplog.at_level(
            logging.WARNING, logger=claw_web_quote_artifact_publisher.__name__):
        assert _publish_quote(history) is False
    assert not _records(caplog, claw_web_quote_artifact_publisher)


# --- chat_failed_turn.save_partial_exchange (line 286) -----------------------


class _PartialStore:
    def __init__(self, *, error=None):
        self.error = error

    async def append_exchange(
            self, uid, conversation_id, user_text, partial_text,
            project_id=None, *, product_scope, **kwargs):
        if self.error is not None:
            raise self.error
        return "chat_" + "a" * 32


def test_partial_exchange_save_error_returns_none_and_logs(caplog):
    store = _PartialStore(error=RuntimeError(SECRET))
    with caplog.at_level(logging.WARNING, logger=chat_failed_turn.__name__):
        assert asyncio.run(chat_failed_turn.save_partial_exchange(
            store, UID, None, "question", "partial answer")) is None
    _only_entry(
        caplog, chat_failed_turn, stage="save_partial_exchange",
        exception="RuntimeError")


def test_partial_exchange_normal_save_returns_id_without_log(caplog):
    store = _PartialStore()
    with caplog.at_level(logging.WARNING, logger=chat_failed_turn.__name__):
        saved = asyncio.run(chat_failed_turn.save_partial_exchange(
            store, UID, None, "question", "partial answer"))
    assert saved == "chat_" + "a" * 32
    assert not _records(caplog, chat_failed_turn)


# --- claw_general_conversation._save_claw_exchange (line 160) ----------------


class _ClawHistory:
    def __init__(self, *, error=None):
        self.error = error

    async def append_exchange(
            self, uid, conversation_id, user_text, answer, project_id,
            *, product_scope, **extra):
        if self.error is not None:
            raise self.error
        return "chat_" + "a" * 32


def _save_claw(monkeypatch, history):
    patch_bound(monkeypatch, "auth_ready", lambda request: True)
    patch_bound(monkeypatch, "current_user_id", lambda request: UID)
    request = SimpleNamespace(app=SimpleNamespace(
        state=SimpleNamespace(history_store=history)))
    return asyncio.run(claw_general_conversation._save_claw_exchange(
        request, conversation_id=None, user_text="question", answer="answer"))


def test_claw_exchange_save_error_returns_none_and_logs(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=claw_general_conversation.__name__):
        assert _save_claw(monkeypatch, _ClawHistory(error=RuntimeError(SECRET))) is None
    _only_entry(
        caplog, claw_general_conversation, stage="save_claw_exchange",
        exception="RuntimeError")


def test_claw_exchange_normal_save_returns_id_without_log(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=claw_general_conversation.__name__):
        saved = _save_claw(monkeypatch, _ClawHistory())
    assert saved == "chat_" + "a" * 32
    assert not _records(caplog, claw_general_conversation)


# --- ops_alert_delivery.enqueue_and_deliver (line 367) -----------------------


class _AlertStore:
    def __init__(self, *, error=None):
        self.error = error

    async def enqueue(self, *, kind, target_id, label):
        if self.error is not None:
            raise self.error
        return None


def _enqueue_alert(store):
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        ops_alert_store=store, ops_alert_notifier=None)))
    return asyncio.run(ops_alert_delivery.enqueue_and_deliver(
        request, kind="product_feedback", target_id="fb_" + "a" * 32, label="chat"))


def test_ops_alert_enqueue_error_returns_none_and_logs(caplog):
    with caplog.at_level(logging.WARNING, logger=ops_alert_delivery.__name__):
        assert _enqueue_alert(_AlertStore(error=RuntimeError(SECRET))) is None
    _only_entry(
        caplog, ops_alert_delivery, stage="enqueue_and_deliver",
        exception="RuntimeError")


def test_ops_alert_enqueue_normal_returns_none_without_log(caplog):
    with caplog.at_level(logging.WARNING, logger=ops_alert_delivery.__name__):
        assert _enqueue_alert(_AlertStore()) is None
    assert not _records(caplog, ops_alert_delivery)
