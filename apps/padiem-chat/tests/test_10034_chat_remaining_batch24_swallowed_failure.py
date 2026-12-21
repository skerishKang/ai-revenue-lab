"""#10034 chat batch 24: 사용자 흐름에 가까운 열 곳의 삼킨 실패가 종류와 자리를 남긴다.

열 곳 모두 응답·반환값은 그대로다. 실패 경로는 예외 종류와 자리를 한 줄 남기고
(메시지는 남기지 않는다), 정상 경로는 한 줄도 남기지 않는다.
"""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

from app import claw_meeting_routes as meeting
from app import document_convert_routes as convert
from _support.swallowed_failure_evidence import (
    assert_silent,
    broken,
    only_entry,
    request_stub,
    returns,
)

USER = "usr_" + "a" * 32
WORKSPACE = "ws_synthetic"
MEETING_REF = "mtg_" + "0" * 32
ACTION_REF = "mct_" + "0" * 32
JOB_ID = "dcj_" + "a" * 32

pytestmark = pytest.mark.asyncio


def _answer(response):
    payload = json.loads(response.body)
    error = payload.get("error")
    code = error.get("code") if isinstance(error, dict) else error
    return response.status_code, code


def _request(*, method="GET", path_params=None, body=b""):
    return request_stub(
        method=method, path_params=path_params or {},
        headers={"content-type": "application/json"}, body=body,
        state=SimpleNamespace())


def _patch_meeting(monkeypatch, store):
    monkeypatch.setattr(
        meeting, "_authority", returns((store, USER, WORKSPACE)))


def _meeting_request(*, method="GET", path_params=None):
    return _request(
        method=method,
        path_params=path_params or {"meeting_ref": MEETING_REF})


# --- claw_meeting_routes: 회의 종료·산출물·조치·되살리기·영구 삭제 -------------------

async def test_meeting_end_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(finish=broken)
    _patch_meeting(monkeypatch, store)
    monkeypatch.setattr(meeting, "_body", returns({}))
    log = meeting._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await meeting.claw_meeting_end(_meeting_request(method="POST"))
    assert _answer(response) == (503, "meeting_records_unavailable")
    entry = only_entry(
        caplog, log, event="claw_meeting_routes", stage="meeting_end")
    assert entry["at"].endswith(":broken")


async def test_meeting_artifact_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(put_artifact=broken)
    _patch_meeting(monkeypatch, store)
    monkeypatch.setattr(
        meeting, "_body",
        returns({"kind": "minutes", "state": "local_only", "filename": "minutes.md"}))
    monkeypatch.setattr(
        meeting, "verified_pc_tool_limits", returns(SimpleNamespace()))
    monkeypatch.setattr(
        meeting, "for_pc_limits",
        lambda limits: SimpleNamespace(meeting_drive_audio_bytes=None))
    log = meeting._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await meeting.claw_meeting_artifact(
            _meeting_request(method="POST"))
    assert _answer(response) == (503, "meeting_records_unavailable")
    entry = only_entry(
        caplog, log, event="claw_meeting_routes", stage="meeting_artifact")
    assert entry["at"].endswith(":broken")


async def test_meeting_action_create_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(add_action=broken)
    _patch_meeting(monkeypatch, store)
    monkeypatch.setattr(
        meeting, "_body",
        returns({"kind": "decision", "summary": "점검 항목"}))
    log = meeting._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await meeting.claw_meeting_action_create(
            _meeting_request(method="POST"))
    assert _answer(response) == (503, "meeting_records_unavailable")
    entry = only_entry(
        caplog, log, event="claw_meeting_routes",
        stage="meeting_action_create")
    assert entry["at"].endswith(":broken")


async def test_meeting_action_trash_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(trash_action=broken)
    _patch_meeting(monkeypatch, store)
    log = meeting._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await meeting.claw_meeting_action(
            _meeting_request(
                method="DELETE", path_params={"action_ref": ACTION_REF}))
    assert _answer(response) == (503, "meeting_records_unavailable")
    entry = only_entry(
        caplog, log, event="claw_meeting_routes", stage="meeting_action_trash")
    assert entry["at"].endswith(":broken")


async def test_meeting_action_get_live_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(get_live_action=broken)
    _patch_meeting(monkeypatch, store)
    log = meeting._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await meeting.claw_meeting_action(
            _meeting_request(path_params={"action_ref": ACTION_REF}))
    assert _answer(response) == (503, "meeting_records_unavailable")
    entry = only_entry(
        caplog, log, event="claw_meeting_routes",
        stage="meeting_action_get_live")
    assert entry["at"].endswith(":broken")


async def test_meeting_action_status_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(decide_action=broken)
    _patch_meeting(monkeypatch, store)
    monkeypatch.setattr(meeting, "_body", returns({"status": "confirmed"}))
    log = meeting._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await meeting.claw_meeting_action(
            _meeting_request(method="PATCH", path_params={"action_ref": ACTION_REF}))
    assert _answer(response) == (503, "meeting_records_unavailable")
    entry = only_entry(
        caplog, log, event="claw_meeting_routes", stage="meeting_action_status")
    assert entry["at"].endswith(":broken")


async def test_meeting_restore_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(
        restore=broken, get_trashed=returns(None),
        unmark_meeting_purging=returns(True))
    _patch_meeting(monkeypatch, store)
    log = meeting._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await meeting.claw_meeting_restore(
            _meeting_request(method="POST"))
    assert _answer(response) == (503, "meeting_records_unavailable")
    entry = only_entry(
        caplog, log, event="claw_meeting_routes", stage="meeting_restore")
    assert entry["at"].endswith(":broken")


async def test_meeting_permanent_delete_mark_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(
        get_trashed=returns({"purging_at": None, "title": "점검 회의"}),
        mark_meeting_purging=broken, purge_meeting=returns(True),
        unmark_meeting_purging=returns(True))
    _patch_meeting(monkeypatch, store)
    monkeypatch.setattr(meeting, "_body", returns({"title": "점검 회의"}))
    log = meeting._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await meeting.claw_meeting_permanent_delete(
            _meeting_request(method="DELETE"))
    assert _answer(response) == (503, "meeting_records_unavailable")
    entry = only_entry(
        caplog, log, event="claw_meeting_routes",
        stage="meeting_permanent_delete_mark")
    assert entry["at"].endswith(":broken")


async def test_meeting_action_restore_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(restore_action=broken)
    _patch_meeting(monkeypatch, store)
    log = meeting._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await meeting.claw_meeting_action_restore(
            _meeting_request(
                method="POST", path_params={"action_ref": ACTION_REF}))
    assert _answer(response) == (503, "meeting_records_unavailable")
    entry = only_entry(
        caplog, log, event="claw_meeting_routes",
        stage="meeting_action_restore")
    assert entry["at"].endswith(":broken")


# --- document_convert_routes: 작업 상세 -------------------------------------------

async def test_convert_job_detail_failure_logs(monkeypatch, caplog):
    ledger = SimpleNamespace(list_items=broken)
    job = SimpleNamespace(id=JOB_ID, public_dict=lambda: {"id": JOB_ID})

    async def resolve_job(request):
        return USER, ledger, object(), job, None

    monkeypatch.setattr(convert, "_resolve_job", resolve_job)
    log = convert._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await convert.convert_job_detail(
            _request(path_params={"job_id": JOB_ID}))
    assert _answer(response) == (503, "document_convert_unavailable")
    entry = only_entry(
        caplog, log, event="document_convert_routes", stage="convert_job_detail")
    assert entry["at"].endswith(":broken")


async def test_convert_job_detail_empty_is_silent(monkeypatch, caplog):
    ledger = SimpleNamespace(list_items=returns([]))
    job = SimpleNamespace(id=JOB_ID, public_dict=lambda: {"id": JOB_ID})

    async def resolve_job(request):
        return USER, ledger, object(), job, None

    monkeypatch.setattr(convert, "_resolve_job", resolve_job)
    log = convert._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await convert.convert_job_detail(
            _request(path_params={"job_id": JOB_ID}))
    assert response.status_code == 200
    assert_silent(caplog, log)
