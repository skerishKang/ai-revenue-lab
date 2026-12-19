"""#10034 chat batch 16 (2/2): 견적 쓰기·승인의 읽기 확인과 사본 찾기 3곳이 종류와 자리를 남긴다.

세 곳 모두 응답은 그대로다(읽기 확인 실패 503, 사본 찾기 실패 503). 돈이 걸린 쓰기는 실패한 쪽에서
Engine도 예약도 하지 않는다. 실패 경로는 예외 종류와 자리를 한 줄 남기고(메시지는 남기지 않는다),
정상 경로는 한 줄도 남기지 않는다.
"""
from __future__ import annotations

import logging

import pytest

from app import claw_web_xlsx_quote_approval_routes as approval_routes
from app import claw_web_xlsx_quote_write_routes as write_routes
from app.workspace_storage import WorkspaceDocumentStore
from _support.swallowed_failure_evidence import BODY, assert_silent, broken, only_entry
from _support.web_quote_approval_gate import setup
from _support.web_quote_write_gate import VALUES, api, prepared

WRITE_LOG = write_routes.__name__
APPROVAL_LOG = approval_routes.__name__

pytestmark = pytest.mark.asyncio


def _code(response):
    return response.json()["error"]["code"]


async def _write_state(monkeypatch):
    app, settings, _meta, r2, db, _history, sel, _src, before, preview = await prepared(
        monkeypatch)
    payload = {**VALUES, "edit_sha256": preview["edit_sha256"]}
    return app, settings, r2, db, sel["selection_ref"], before, payload


def _workcopy_lookup_fails_on_the_second_call(monkeypatch):
    """승인된 사본을 읽는 앞 단계(검증 내려받기)는 통과하고, 쓰기 쪽 사본 찾기에서 실패한다."""
    original = WorkspaceDocumentStore.find_approved_web_xlsx_workcopy
    calls = []

    async def flaky(self, *args, **kwargs):
        calls.append(1)
        if len(calls) >= 2:
            raise RuntimeError(BODY)
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(WorkspaceDocumentStore, "find_approved_web_xlsx_workcopy", flaky)
    return calls


def _receipts(db):
    return db.execute("SELECT count(*) AS n FROM claw_web_xlsx_quote_edit_receipts").fetchone()["n"]


async def test_quote_write_read_receipt_failure_logs_and_answers_503(monkeypatch, caplog):
    app, settings, _r2, db, ref, _before, _payload = await _write_state(monkeypatch)
    monkeypatch.setattr(app.state.web_xlsx_p01_owner_decision_store, "load_status", broken)
    with caplog.at_level(logging.WARNING, logger=WRITE_LOG):
        response = await api(app, settings, ref, "status")
    assert response.status_code == 503
    assert _code(response) == "web_xlsx_read_receipt_unavailable"
    entry = only_entry(
        caplog, WRITE_LOG, event="claw_web_xlsx_quote_write_routes",
        stage="quote_write_original_read_receipt")
    assert entry["at"].endswith(":broken")
    db.close()


async def test_quote_write_workcopy_failure_logs_and_neither_reserves_nor_writes(
    monkeypatch, caplog
):
    app, settings, r2, db, ref, before, payload = await _write_state(monkeypatch)
    lookups = _workcopy_lookup_fails_on_the_second_call(monkeypatch)
    with caplog.at_level(logging.WARNING, logger=WRITE_LOG):
        response = await api(app, settings, ref, "commit", method="POST", data=payload)
    assert response.status_code == 503
    assert _code(response) == "web_xlsx_write_workcopy_unavailable"
    assert len(lookups) == 2
    assert app.state.web_xlsx_quote_write_client.calls == []
    assert _receipts(db) == 0
    assert r2.objects == before
    entry = only_entry(
        caplog, WRITE_LOG, event="claw_web_xlsx_quote_write_routes",
        stage="quote_write_find_workcopy")
    assert entry["at"].endswith(":flaky")
    db.close()


async def test_quote_write_status_and_commit_are_silent(monkeypatch, caplog):
    app, settings, r2, db, ref, before, payload = await _write_state(monkeypatch)
    with caplog.at_level(logging.WARNING, logger=WRITE_LOG):
        assert (await api(app, settings, ref, "status")).status_code == 404
        committed = await api(app, settings, ref, "commit", method="POST", data=payload)
        status = await api(app, settings, ref, "status")
    assert committed.status_code == 201, committed.text
    assert status.status_code == 200
    assert len(r2.objects) == len(before) + 1
    assert_silent(caplog, WRITE_LOG)
    db.close()


async def test_quote_approval_workcopy_failure_logs_and_never_calls_the_engine(
    monkeypatch, caplog
):
    app, settings, r2, db, sel, before, payload, client = await setup(monkeypatch)
    lookups = _workcopy_lookup_fails_on_the_second_call(monkeypatch)
    with caplog.at_level(logging.WARNING, logger=APPROVAL_LOG):
        response = await api(
            app, settings, sel["selection_ref"], "request", method="POST", data=payload)
    assert response.status_code == 503
    assert _code(response) == "write_workcopy_unavailable"
    assert len(lookups) == 2
    assert client.started == []
    assert r2.objects == before
    entry = only_entry(
        caplog, APPROVAL_LOG, event="claw_web_xlsx_quote_approval_routes",
        stage="quote_approval_find_workcopy")
    assert entry["at"].endswith(":flaky")
    db.close()


async def test_quote_approval_request_is_silent(monkeypatch, caplog):
    app, settings, _r2, db, sel, _before, payload, client = await setup(monkeypatch)
    with caplog.at_level(logging.WARNING, logger=APPROVAL_LOG):
        response = await api(
            app, settings, sel["selection_ref"], "request", method="POST", data=payload)
    assert response.status_code == 202, response.text
    assert len(client.started) == 1
    assert_silent(caplog, APPROVAL_LOG)
    db.close()
