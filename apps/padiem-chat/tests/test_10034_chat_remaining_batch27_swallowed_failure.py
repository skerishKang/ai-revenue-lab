"""#10034 chat batch 27: swallowed failures in four core route modules are logged."""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

from app import chat_pc_drive as drive
from app import chat_routes as chat
from app import claw_routes as claw
from app import pc_file_exchange_routes as exchange
from _support.swallowed_failure_evidence import (
    assert_silent,
    broken,
    only_entry,
    request_stub,
    returns,
)

USER = "usr_" + "a" * 32
CONVERSATION = "chat_" + "a" * 32
RUN_ID = "chat_pcq_" + "a" * 32

pytestmark = pytest.mark.asyncio


def _status(response):
    payload = json.loads(response.body)
    error = payload.get("error")
    code = error.get("code") if isinstance(error, dict) else error
    return response.status_code, code


def _request(**kwargs):
    kwargs.setdefault("state", SimpleNamespace())
    return request_stub(**kwargs)


# --- claw_routes ------------------------------------------------------------------

async def test_manual_sender_cap_failure_logs_and_returns_member_limit(
        monkeypatch, caplog):
    monkeypatch.setattr(claw, "current_user_id", lambda request: USER)
    monkeypatch.setattr(claw, "verified_pc_tool_limits", broken)
    log = claw._logger.name
    with caplog.at_level(logging.WARNING, logger=log):
        value = await claw._manual_sender_cap(_request())
    assert value == claw.MEMBER_LIMITS.util_quote_sender_chars
    entry = only_entry(
        caplog, log, event="claw_routes", stage="manual_sender_cap")
    assert entry["at"].endswith(":broken")


async def test_manual_sender_cap_success_is_silent(monkeypatch, caplog):
    monkeypatch.setattr(claw, "current_user_id", lambda request: USER)
    monkeypatch.setattr(claw, "verified_pc_tool_limits", returns(SimpleNamespace()))
    monkeypatch.setattr(
        claw, "for_pc_limits",
        lambda verified: SimpleNamespace(util_quote_sender_chars=4096))
    log = claw._logger.name
    with caplog.at_level(logging.WARNING, logger=log):
        value = await claw._manual_sender_cap(_request())
    assert value == 4096
    assert_silent(caplog, log)


async def test_resolve_intake_session_reference_failure_logs(
        monkeypatch, caplog):
    store = SimpleNamespace(get_conversation=broken)
    request = _request(state=SimpleNamespace(history_store=store))
    monkeypatch.setattr(claw, "auth_ready", lambda request: True)
    monkeypatch.setattr(claw, "current_user_id", lambda request: USER)
    monkeypatch.setattr(claw, "validate_conversation_id", lambda value: CONVERSATION)
    log = claw._logger.name
    with caplog.at_level(logging.WARNING, logger=log):
        result, response = await claw._resolve_intake_session_reference(
            request, {"conversation_id": CONVERSATION})
    assert result is None and _status(response) == (
        503, "conversation_authority_unavailable")
    entry = only_entry(
        caplog, log, event="claw_routes",
        stage="resolve_intake_session_reference")
    assert entry["at"].endswith(":broken")


async def test_wait_for_claw_execute_receipt_failure_logs(
        monkeypatch, caplog):
    monkeypatch.setattr(claw.asyncio, "sleep", returns(None))
    monkeypatch.setattr(claw.time, "monotonic", lambda: 0.0)
    store = SimpleNamespace(read=broken)
    log = claw._logger.name
    with caplog.at_level(logging.WARNING, logger=log):
        result = await claw._wait_for_claw_execute_receipt(store, USER, "key")
    assert result is None
    entry = only_entry(
        caplog, log, event="claw_routes",
        stage="wait_for_claw_execute_receipt")
    assert entry["at"].endswith(":broken")


async def test_settle_claw_execute_receipt_release_failure_logs(caplog):
    store = SimpleNamespace(release=broken)
    log = claw._logger.name
    with caplog.at_level(logging.WARNING, logger=log):
        result = await claw._settle_claw_execute_receipt(
            store, USER, "key", "claim", None)
    assert result is None
    entry = only_entry(
        caplog, log, event="claw_routes",
        stage="settle_claw_execute_receipt_release")
    assert entry["at"].endswith(":broken")


async def test_settle_claw_execute_receipt_complete_failure_logs(caplog):
    store = SimpleNamespace(complete=broken)
    log = claw._logger.name
    with caplog.at_level(logging.WARNING, logger=log):
        await claw._settle_claw_execute_receipt(
            store, USER, "key", "claim", (0.0, 200, b"ok", ()))
    entries = [
        json.loads(record.getMessage()) for record in caplog.records
        if record.name == log
    ]
    assert [entry["stage"] for entry in entries] == [
        "settle_claw_execute_receipt_read",
        "settle_claw_execute_receipt_complete",
    ]


async def test_record_claw_run_history_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(record_claw_run=broken)
    request = _request(state=SimpleNamespace(history_store=store))
    monkeypatch.setattr(claw, "auth_ready", lambda request: True)
    monkeypatch.setattr(claw, "current_user_id", lambda request: USER)
    log = claw._logger.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await claw._record_claw_run_history(
            request, run_id="run-1", channel="web", action="auto",
            title="t", status="completed", result_text="r", artifact=None)
    assert _status(response) == (503, "run_history_write_failed")
    entry = only_entry(
        caplog, log, event="claw_routes", stage="record_claw_run_history")
    assert entry["at"].endswith(":broken")


async def test_record_claw_run_history_success_is_silent(monkeypatch, caplog):
    calls = []

    async def record(**kwargs):
        calls.append(kwargs)

    store = SimpleNamespace(record_claw_run=record)
    request = _request(state=SimpleNamespace(history_store=store))
    monkeypatch.setattr(claw, "auth_ready", lambda request: True)
    monkeypatch.setattr(claw, "current_user_id", lambda request: USER)
    log = claw._logger.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await claw._record_claw_run_history(
            request, run_id="run-1", channel="web", action="auto",
            title="t", status="completed", result_text="r", artifact=None)
    assert response is None and len(calls) == 1
    assert_silent(caplog, log)


# --- pc_file_exchange_routes ------------------------------------------------------

async def test_live_links_failure_logs_and_success_is_silent(caplog):
    log = exchange._LOG.name
    bad_store = SimpleNamespace(links_for_owner=broken)
    bad = _request(state=SimpleNamespace(pc_device_pairing_store=bad_store))
    with caplog.at_level(logging.WARNING, logger=log):
        response = await exchange._live_links(bad, USER)
    assert _status(response) == (503, "pc_pairing_unavailable")
    entry = only_entry(
        caplog, log, event="pc_file_exchange_routes", stage="live_links")
    assert entry["at"].endswith(":broken")

    caplog.clear()
    good_store = SimpleNamespace(links_for_owner=returns([{"id": "pc"}]))
    good = _request(state=SimpleNamespace(pc_device_pairing_store=good_store))
    with caplog.at_level(logging.WARNING, logger=log):
        links = await exchange._live_links(good, USER)
    assert links == [{"id": "pc"}]
    assert_silent(caplog, log)


async def test_stage_run_failure_logs_and_success_is_silent(monkeypatch, caplog):
    monkeypatch.setattr(exchange, "_new_lane_run_id", lambda: RUN_ID)
    log = exchange._LOG.name
    bad = _request(state=SimpleNamespace(history_store=SimpleNamespace(
        record_chat_pc_drive_run=broken)))
    with caplog.at_level(logging.WARNING, logger=log):
        response = await exchange._stage_run(
            bad, uid=USER, workspace_id="ws", note="긴 메모")
    assert _status(response) == (503, "chat_pc_store_unavailable")
    entry = only_entry(
        caplog, log, event="pc_file_exchange_routes", stage="stage_run")
    assert entry["at"].endswith(":broken")

    caplog.clear()
    good = _request(state=SimpleNamespace(history_store=SimpleNamespace(
        record_chat_pc_drive_run=returns(CONVERSATION))))
    with caplog.at_level(logging.WARNING, logger=log):
        result = await exchange._stage_run(
            good, uid=USER, workspace_id="ws", note="긴 메모")
    assert result == (RUN_ID, CONVERSATION)
    assert_silent(caplog, log)


async def test_continued_run_failure_logs(monkeypatch, caplog):
    log = exchange._LOG.name
    request = _request(state=SimpleNamespace(
        history_store=SimpleNamespace(get_claw_run=broken)))
    with caplog.at_level(logging.WARNING, logger=log):
        response = await exchange._continued_run(
            request, uid=USER, workspace_id="ws", run_id=RUN_ID)
    assert _status(response) == (503, "chat_pc_store_unavailable")
    entry = only_entry(
        caplog, log, event="pc_file_exchange_routes", stage="continued_run")
    assert entry["at"].endswith(":broken")


async def test_dispatch_row_failure_logs_and_missing_is_silent(caplog):
    log = exchange._LOG.name
    bad = _request(state=SimpleNamespace(history_store=SimpleNamespace(
        get_oracle_mesh_dispatch_for_owner=broken)))
    with caplog.at_level(logging.WARNING, logger=log):
        response = await exchange._dispatch_row(bad, USER, "dispatch-1")
    assert _status(response) == (503, "oracle_mesh_dispatch_unavailable")
    entry = only_entry(
        caplog, log, event="pc_file_exchange_routes", stage="dispatch_row")
    assert entry["at"].endswith(":broken")

    caplog.clear()
    missing = _request(state=SimpleNamespace(history_store=SimpleNamespace(
        get_oracle_mesh_dispatch_for_owner=returns(None))))
    with caplog.at_level(logging.WARNING, logger=log):
        response = await exchange._dispatch_row(missing, USER, "dispatch-1")
    assert _status(response) == (404, "pc_dispatch_not_found")
    assert_silent(caplog, log)


async def test_stored_output_run_failure_logs(caplog):
    log = exchange._LOG.name
    store = SimpleNamespace(
        get_claw_run=broken, read_oracle_mesh_original=returns(None))
    request = _request(state=SimpleNamespace(history_store=store))
    with caplog.at_level(logging.WARNING, logger=log):
        data, response = await exchange._stored_output(
            request, USER, {"dispatch_id": "d1", "run_id": RUN_ID})
    assert data is None and _status(response) == (503, "oracle_mesh_run_unavailable")
    entry = only_entry(
        caplog, log, event="pc_file_exchange_routes", stage="stored_output_run")
    assert entry["at"].endswith(":broken")


async def test_lane_file_bytes_ticket_failure_logs(caplog):
    log = exchange._LOG.name

    def broken_ticket(uid):
        raise RuntimeError("synthetic-private-failure-marker")

    client = SimpleNamespace(ready=True, read_ticket=broken_ticket)
    request = _request(state=SimpleNamespace(file_lane_client=client))
    with caplog.at_level(logging.WARNING, logger=log):
        data, response = await exchange._lane_file_bytes(
            request, USER, "file_" + "a" * 32)
    assert data is None and _status(response) == (503, "file_lane_unavailable")
    entry = only_entry(
        caplog, log, event="pc_file_exchange_routes", stage="lane_file_ticket")
    assert entry["at"].endswith(":broken_ticket")


async def test_reference_text_extract_failure_logs(monkeypatch, caplog):
    log = exchange._LOG.name

    def broken_extract(content):
        raise RuntimeError("synthetic-private-failure-marker")

    from padiem_ai_core import document_normalization
    monkeypatch.setattr(document_normalization, "extract_docx_text", broken_extract)
    with caplog.at_level(logging.WARNING, logger=log):
        with pytest.raises(exchange._ReferenceExtractionUnavailable):
            exchange._reference_text("a.docx", bytes([0xff, 0xfe]))
    entry = only_entry(
        caplog, log, event="pc_file_exchange_routes",
        stage="reference_text_extract")
    assert entry["at"].endswith(":broken_extract")


async def test_reference_text_plain_text_is_silent(caplog):
    log = exchange._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        value = exchange._reference_text("a.txt", b"hello")
    assert value == "hello"
    assert_silent(caplog, log)


# --- chat_pc_drive ----------------------------------------------------------------

async def test_close_pc_lane_failure_logs_and_returns_none(caplog):
    class BadState:
        @property
        def pc_lane_closed(self):
            return None

        @pc_lane_closed.setter
        def pc_lane_closed(self, value):
            raise RuntimeError("synthetic-private-failure-marker")

    log = drive._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        result = drive._close_pc_lane(
            SimpleNamespace(state=BadState()), "closed")
    assert result is None
    entry = only_entry(
        caplog, log, event="chat_pc_drive", stage="close_pc_lane")
    assert entry["at"].endswith(":pc_lane_closed")


async def test_pc_scope_notice_failure_logs_and_success_is_silent(
        monkeypatch, caplog):
    monkeypatch.setattr(drive, "auth_ready", lambda request: True)
    monkeypatch.setattr(drive, "current_user_id", lambda request: USER)
    log = drive._LOG.name
    bad = _request(state=SimpleNamespace(history_store=SimpleNamespace(
        get_pc_run_scope_notice=broken)))
    with caplog.at_level(logging.WARNING, logger=log):
        notice = await drive.pc_scope_notice_for_run(bad, run_id="run-1")
    assert notice is None
    entry = only_entry(
        caplog, log, event="chat_pc_drive", stage="scope_notice")
    assert entry["at"].endswith(":broken")

    caplog.clear()
    good = _request(state=SimpleNamespace(history_store=SimpleNamespace(
        get_pc_run_scope_notice=returns("목록만 조회합니다"))))
    with caplog.at_level(logging.WARNING, logger=log):
        notice = await drive.pc_scope_notice_for_run(good, run_id="run-1")
    assert notice == "목록만 조회합니다"
    assert_silent(caplog, log)


async def test_append_lane_notice_get_run_failure_logs(caplog):
    store = SimpleNamespace(get_claw_run=broken)
    log = drive._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        result = await drive._append_lane_notice(
            _request(), store, uid=USER, run_id="run-1",
            content="notice", status="failed")
    assert result is False
    entry = only_entry(
        caplog, log, event="chat_pc_drive",
        stage="append_lane_notice_get_run")
    assert entry["at"].endswith(":broken")


async def test_append_lane_notice_append_failure_logs(caplog):
    store = SimpleNamespace(
        get_claw_run=returns({"action": "general", "result_summary": "x"}),
        append_local_task_result=broken,
    )
    log = drive._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        result = await drive._append_lane_notice(
            _request(), store, uid=USER, run_id="run-1",
            content="notice", status="failed")
    assert result is False
    entry = only_entry(
        caplog, log, event="chat_pc_drive",
        stage="append_lane_notice_append")
    assert entry["at"].endswith(":broken")


# --- chat_routes ------------------------------------------------------------------

async def test_close_stream_failure_logs_and_success_is_silent(caplog):
    class BadStream:
        async def aclose(self):
            raise RuntimeError("synthetic-private-failure-marker")

    log = chat._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        await chat._close_stream(BadStream())
    entry = only_entry(
        caplog, log, event="chat_routes", stage="close_stream")
    assert entry["at"].endswith(":aclose")

    caplog.clear()

    class GoodStream:
        async def aclose(self):
            return None

    with caplog.at_level(logging.WARNING, logger=log):
        await chat._close_stream(GoodStream())
    assert_silent(caplog, log)


async def test_stream_context_existing_failure_logs(caplog):
    store = SimpleNamespace(get_conversation=broken)
    timing = SimpleNamespace(mark=lambda stage: None)
    log = chat._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response, values = await chat._api_chat_stream_context(
            _request(), timing, USER, store, None, [], CONVERSATION, None, {})
    assert values is None
    assert _status(response) == (503, "history_unavailable")
    entry = only_entry(
        caplog, log, event="chat_routes", stage="stream_context_existing")
    assert entry["at"].endswith(":broken")


async def test_stream_context_project_failure_logs(caplog):
    class Store:
        async def get_project(self, uid, project_id):
            raise RuntimeError("synthetic-private-failure-marker")

    timing = SimpleNamespace(mark=lambda stage: None)
    log = chat._LOG.name
    request = _request(state=SimpleNamespace())
    with caplog.at_level(logging.WARNING, logger=log):
        response, values = await chat._api_chat_stream_context(
            request, timing, USER, Store(), None, [], None, "proj_" + "a" * 32,
            {})
    assert values is None
    assert _status(response) == (503, "history_unavailable")
    entry = only_entry(
        caplog, log, event="chat_routes", stage="stream_context_project")
    assert entry["at"].endswith(":get_project")
