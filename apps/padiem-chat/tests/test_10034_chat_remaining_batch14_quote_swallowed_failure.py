"""#10034 chat batch 14 (2/2): 견적 쓰기·승인 6곳의 삼킨 실패가 종류와 자리를 남긴다.

여섯 곳 모두 응답은 그대로다(예약 실패 409, 결과를 알 수 없음 503). 돈이 걸린 쓰기는
한 번뿐이라 실패해도 다시 쓰지 않는 것도 같이 확인한다. 실패 경로는 예외 종류와 자리를 한 줄 남기고
(메시지는 남기지 않는다), 정상 경로는 한 줄도 남기지 않는다.
"""
from __future__ import annotations

import logging

import pytest

from app import claw_web_xlsx_quote_approval_routes as approval_routes
from app import claw_web_xlsx_quote_write_routes as write_routes
from app.claw_web_xlsx_quote_write_owner_decision import D1WebQuoteWriteOwnerDecisionStore
from app.claw_web_xlsx_quote_write_pause_store import D1WebQuoteWritePauseStore
from app.claw_web_xlsx_quote_write_store import D1WebQuoteWriteReceiptStore
from app.workspace_storage import WorkspaceDocumentStore
from _support.swallowed_failure_evidence import assert_silent, broken, only_entry
from _support.web_quote_approval_gate import setup
from _support.web_quote_write_gate import VALUES, api, prepared

WRITE_LOG = write_routes.__name__
APPROVAL_LOG = approval_routes.__name__

pytestmark = pytest.mark.asyncio


def _code(response):
    return response.json()["error"]["code"]


# --- 쓰기 경로: claw_web_xlsx_quote_write_routes -----------------------------------------

async def _write_state(monkeypatch):
    app, settings, _meta, r2, db, _history, sel, _src, before, preview = await prepared(
        monkeypatch)
    payload = {**VALUES, "edit_sha256": preview["edit_sha256"]}
    return app, settings, r2, db, sel["selection_ref"], before, payload


async def test_quote_write_reserve_failure_logs_and_answers_409(monkeypatch, caplog):
    app, settings, r2, db, ref, before, payload = await _write_state(monkeypatch)
    monkeypatch.setattr(D1WebQuoteWriteReceiptStore, "reserve", broken)
    with caplog.at_level(logging.WARNING, logger=WRITE_LOG):
        response = await api(app, settings, ref, "commit", method="POST", data=payload)
    assert response.status_code == 409
    assert _code(response) == "web_xlsx_edit_already_reserved_or_ledger_unavailable"
    assert app.state.web_xlsx_quote_write_client.calls == []
    assert r2.objects == before
    entry = only_entry(
        caplog, WRITE_LOG, event="claw_web_xlsx_quote_write_routes",
        stage="quote_write_ledger_reserve")
    assert entry["at"].endswith(":broken")
    db.close()


async def test_quote_write_completion_failure_logs_and_answers_503(monkeypatch, caplog):
    app, settings, r2, db, ref, before, payload = await _write_state(monkeypatch)
    monkeypatch.setattr(WorkspaceDocumentStore, "create_authorized_web_quote_revision", broken)
    with caplog.at_level(logging.WARNING, logger=WRITE_LOG):
        response = await api(app, settings, ref, "commit", method="POST", data=payload)
    assert response.status_code == 503
    assert _code(response) == "web_xlsx_write_completion_unknown"
    assert len(app.state.web_xlsx_quote_write_client.calls) == 1
    assert r2.objects == before
    entry = only_entry(
        caplog, WRITE_LOG, event="claw_web_xlsx_quote_write_routes",
        stage="quote_write_complete")
    assert entry["at"].endswith(":broken")
    # 한 번뿐인 쓰기: 결과를 모르는 채로 다시 쓰지 않는다. 겹친 요청은 예약이 막고,
    # 그 한 줄은 저장소 장애가 아니라 중복 키(IntegrityError)로 읽힌다.
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=WRITE_LOG):
        again = await api(app, settings, ref, "commit", method="POST", data=payload)
    assert again.status_code == 409
    assert len(app.state.web_xlsx_quote_write_client.calls) == 1
    only_entry(
        caplog, WRITE_LOG, event="claw_web_xlsx_quote_write_routes",
        stage="quote_write_ledger_reserve", exception="IntegrityError")
    db.close()


async def test_quote_write_commit_is_silent(monkeypatch, caplog):
    app, settings, r2, db, ref, before, payload = await _write_state(monkeypatch)
    with caplog.at_level(logging.WARNING, logger=WRITE_LOG):
        response = await api(app, settings, ref, "commit", method="POST", data=payload)
    assert response.status_code == 201, response.text
    assert len(r2.objects) == len(before) + 1
    assert_silent(caplog, WRITE_LOG)
    db.close()


# --- 승인 경로: claw_web_xlsx_quote_approval_routes --------------------------------------

async def _request(app, settings, sel, payload):
    return await api(app, settings, sel["selection_ref"], "request", method="POST", data=payload)


async def _decide(app, settings, sel):
    return await api(
        app, settings, sel["selection_ref"], "decision", method="POST",
        data={"decision": "approve"})


async def test_quote_approval_reserve_failure_logs_and_answers_409(monkeypatch, caplog):
    app, settings, r2, db, sel, before, payload, client = await setup(monkeypatch)
    monkeypatch.setattr(D1WebQuoteWritePauseStore, "reserve", broken)
    with caplog.at_level(logging.WARNING, logger=APPROVAL_LOG):
        response = await _request(app, settings, sel, payload)
    assert response.status_code == 409
    assert _code(response) == "write_request_already_reserved_or_unavailable"
    assert client.started == []
    assert r2.objects == before
    entry = only_entry(
        caplog, APPROVAL_LOG, event="claw_web_xlsx_quote_approval_routes",
        stage="quote_approval_reserve")
    assert entry["at"].endswith(":broken")
    db.close()


async def test_quote_approval_start_pause_failure_logs_and_answers_503(monkeypatch, caplog):
    app, settings, r2, db, sel, before, payload, client = await setup(
        monkeypatch, "start_unknown")
    with caplog.at_level(logging.WARNING, logger=APPROVAL_LOG):
        response = await _request(app, settings, sel, payload)
    assert response.status_code == 503
    assert _code(response) == "engine_write_pause_unknown"
    assert len(client.started) == 1
    assert r2.objects == before
    entry = only_entry(
        caplog, APPROVAL_LOG, event="claw_web_xlsx_quote_approval_routes",
        stage="quote_approval_start_pause")
    assert entry["at"].endswith(":start_pause")
    db.close()


async def test_quote_approval_request_is_silent(monkeypatch, caplog):
    app, settings, r2, db, sel, before, payload, client = await setup(monkeypatch)
    with caplog.at_level(logging.WARNING, logger=APPROVAL_LOG):
        response = await _request(app, settings, sel, payload)
    assert response.status_code == 202, response.text
    assert len(client.started) == 1
    assert_silent(caplog, APPROVAL_LOG)
    db.close()


async def test_quote_approval_decision_reserve_failure_logs_and_answers_409(
    monkeypatch, caplog
):
    app, settings, r2, db, sel, before, payload, client = await setup(monkeypatch)
    with caplog.at_level(logging.WARNING, logger=APPROVAL_LOG):
        assert (await _request(app, settings, sel, payload)).status_code == 202
        monkeypatch.setattr(D1WebQuoteWriteOwnerDecisionStore, "reserve", broken)
        response = await _decide(app, settings, sel)
    assert response.status_code == 409
    assert _code(response) == "owner_write_decision_already_consumed"
    assert client.resumed == []
    assert r2.objects == before
    entry = only_entry(
        caplog, APPROVAL_LOG, event="claw_web_xlsx_quote_approval_routes",
        stage="quote_approval_decision_reserve")
    assert entry["at"].endswith(":broken")
    db.close()


async def test_quote_approval_completion_failure_logs_and_answers_503(monkeypatch, caplog):
    app, settings, r2, db, sel, before, payload, client = await setup(monkeypatch)
    with caplog.at_level(logging.WARNING, logger=APPROVAL_LOG):
        assert (await _request(app, settings, sel, payload)).status_code == 202
        monkeypatch.setattr(
            WorkspaceDocumentStore, "create_authorized_web_quote_revision", broken)
        response = await _decide(app, settings, sel)
    assert response.status_code == 503
    assert _code(response) == "engine_write_completion_unknown"
    assert len(client.resumed) == 1
    assert r2.objects == before
    entry = only_entry(
        caplog, APPROVAL_LOG, event="claw_web_xlsx_quote_approval_routes",
        stage="quote_approval_complete")
    assert entry["at"].endswith(":broken")
    # 결정은 이미 쓰였으니 같은 결정을 다시 받아 Engine을 또 부르지 않는다. 그 한 줄은
    # 저장소 장애가 아니라 중복 키(IntegrityError)로 읽힌다.
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=APPROVAL_LOG):
        again = await _decide(app, settings, sel)
    assert again.status_code == 409
    assert len(client.resumed) == 1
    only_entry(
        caplog, APPROVAL_LOG, event="claw_web_xlsx_quote_approval_routes",
        stage="quote_approval_decision_reserve", exception="IntegrityError")
    db.close()


async def test_quote_approval_decision_is_silent(monkeypatch, caplog):
    app, settings, r2, db, sel, before, payload, client = await setup(monkeypatch)
    with caplog.at_level(logging.WARNING, logger=APPROVAL_LOG):
        assert (await _request(app, settings, sel, payload)).status_code == 202
        response = await _decide(app, settings, sel)
    assert response.status_code == 201, response.text
    assert response.json()["revised_xlsx_created"] is True
    assert len(r2.objects) == len(before) + 1
    assert_silent(caplog, APPROVAL_LOG)
    db.close()
