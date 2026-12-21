"""#10034 chat batch 22: 사용자 흐름에 가까운 열 곳의 삼킨 실패가 종류와 자리를 남긴다.

열 곳 모두 응답·반환값은 그대로다. 실패 경로는 예외 종류와 자리를 한 줄 남기고
(메시지는 남기지 않는다), 정상 경로는 한 줄도 남기지 않는다.
"""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

from app import calendar_routes
from app import claw_meeting_routes
from app import claw_memory_routes
from _support.swallowed_failure_evidence import (
    assert_silent,
    broken,
    only_entry,
    request_stub,
    returns,
    returns_value,
)

USER = "usr_" + "a" * 32
WORKSPACE = "ws_synthetic"
MEMORY_ID = "mem_" + "a" * 32
LOG_ID = "log_" + "a" * 32
MEETING_REF = "mtg_" + "0" * 32

pytestmark = pytest.mark.asyncio


def _answer(response):
    """(status, first nested error code) of a JSON response."""
    payload = json.loads(response.body)
    error = payload.get("error")
    code = error.get("code") if isinstance(error, dict) else error
    return response.status_code, code


def _request(*, method="GET", query=None, path_params=None, body=b""):
    return request_stub(
        method=method, query_params=query or {}, path_params=path_params or {},
        headers={"content-type": "application/json"}, body=body,
        state=SimpleNamespace())


# --- calendar_routes: 업무 기록 되살리기·영구 삭제 ----------------------------------

def _patch_calendar(monkeypatch, store):
    monkeypatch.setattr(calendar_routes, "_require_owner", returns_value(USER))
    monkeypatch.setattr(
        calendar_routes, "_get_calendar_store", returns_value(store))
    monkeypatch.setattr(
        calendar_routes, "_resolve_memory_workspace", returns(WORKSPACE))


async def test_work_log_restore_lookup_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(
        get_trashed_work_log=broken, restore_work_log=returns(True),
        unmark_work_log_purging=returns(True))
    _patch_calendar(monkeypatch, store)
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await calendar_routes.calendar_work_log_restore(
            _request(method="POST", path_params={"log_id": LOG_ID}))
    assert _answer(response) == (500, "work_log_mutation_failed")
    entry = only_entry(
        caplog, log, event="calendar_routes",
        stage="work_log_restore_get_trashed")
    assert entry["at"].endswith(":broken")


async def test_work_log_restore_failure_logs(monkeypatch, caplog):
    trashed = SimpleNamespace(
        purging_at=None, deleted_at="2026-12-19T00:00:00Z")
    store = SimpleNamespace(
        get_trashed_work_log=returns(trashed), restore_work_log=broken,
        unmark_work_log_purging=returns(True))
    _patch_calendar(monkeypatch, store)
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await calendar_routes.calendar_work_log_restore(
            _request(method="POST", path_params={"log_id": LOG_ID}))
    assert _answer(response) == (500, "work_log_mutation_failed")
    entry = only_entry(
        caplog, log, event="calendar_routes", stage="work_log_restore")
    assert entry["at"].endswith(":broken")


async def test_work_log_restore_missing_is_silent(monkeypatch, caplog):
    store = SimpleNamespace(
        get_trashed_work_log=returns(None), restore_work_log=broken,
        unmark_work_log_purging=returns(True))
    _patch_calendar(monkeypatch, store)
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await calendar_routes.calendar_work_log_restore(
            _request(method="POST", path_params={"log_id": LOG_ID}))
    assert _answer(response) == (404, "work_log_not_found")
    assert_silent(caplog, log)


async def test_work_log_permanent_delete_lookup_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(
        get_trashed_work_log=broken, mark_work_log_purging=returns(True),
        unmark_work_log_purging=returns(True), purge_work_log=returns(True))
    _patch_calendar(monkeypatch, store)
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await calendar_routes.calendar_work_log_permanent_delete(
            _request(method="DELETE", path_params={"log_id": LOG_ID}))
    assert _answer(response) == (500, "work_log_mutation_failed")
    entry = only_entry(
        caplog, log, event="calendar_routes",
        stage="work_log_permanent_delete_get_trashed")
    assert entry["at"].endswith(":broken")


# --- claw_memory_routes: 영구 삭제 중 표시 해제 실패 --------------------------------

def _patch_memory_owner(monkeypatch):
    monkeypatch.setattr(claw_memory_routes, "_require_owner", lambda request: USER)
    monkeypatch.setattr(
        claw_memory_routes, "_resolve_memory_workspace", returns(WORKSPACE))


def _memory_request():
    return _request(method="DELETE", path_params={"memory_id": MEMORY_ID})


async def test_memory_permanent_delete_unmark_failure_logs(monkeypatch, caplog):
    _patch_memory_owner(monkeypatch)
    record = {"purging_at": None, "name": "기억"}
    store = SimpleNamespace(
        mark_approved_memory_purging=returns(True),
        unmark_approved_memory_purging=broken,
        purge_approved_memory=broken)
    monkeypatch.setattr(
        claw_memory_routes, "_trashed_memory_record",
        returns((store, WORKSPACE, record, None)))
    monkeypatch.setattr(
        claw_memory_routes, "_read_json_body", returns({"name": "기억"}))
    log = claw_memory_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await claw_memory_routes.claw_memory_permanent_delete(
            _memory_request())
    assert _answer(response) == (503, "approved_memory_write_failed")
    entries = [r for r in caplog.records if r.name == log]
    stages = [json.loads(r.getMessage())["stage"] for r in entries]
    assert "memory_permanent_delete_unmark_failed" in stages
    assert "memory_permanent_delete" in stages


async def test_memory_permanent_delete_not_purged_unmark_failure_logs(
        monkeypatch, caplog):
    _patch_memory_owner(monkeypatch)
    record = {"purging_at": None, "name": "기억"}
    store = SimpleNamespace(
        mark_approved_memory_purging=returns(True),
        unmark_approved_memory_purging=broken,
        purge_approved_memory=returns(False))
    monkeypatch.setattr(
        claw_memory_routes, "_trashed_memory_record",
        returns((store, WORKSPACE, record, None)))
    monkeypatch.setattr(
        claw_memory_routes, "_read_json_body", returns({"name": "기억"}))
    log = claw_memory_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await claw_memory_routes.claw_memory_permanent_delete(
            _memory_request())
    assert _answer(response) == (404, "approved_memory_not_found")
    entry = only_entry(
        caplog, log, event="claw_memory_routes",
        stage="memory_permanent_delete_unmark_not_purged")
    assert entry["at"].endswith(":broken")


# --- claw_meeting_routes: 회의 목록·생성·상세·이름 변경 -----------------------------

def _patch_meeting(monkeypatch, store):
    monkeypatch.setattr(
        claw_meeting_routes, "_authority",
        returns((store, USER, WORKSPACE)))


def _meeting_request(*, method="GET", path_params=None):
    return _request(
        method=method,
        path_params=path_params or {"meeting_ref": MEETING_REF})


async def test_meetings_list_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(list_owner=broken)
    _patch_meeting(monkeypatch, store)
    log = claw_meeting_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await claw_meeting_routes.claw_meetings(_meeting_request())
    assert _answer(response) == (503, "meeting_records_unavailable")
    entry = only_entry(
        caplog, log, event="claw_meeting_routes", stage="meetings_list")
    assert entry["at"].endswith(":broken")


async def test_meetings_list_empty_is_silent(monkeypatch, caplog):
    store = SimpleNamespace(list_owner=returns([]))
    _patch_meeting(monkeypatch, store)
    log = claw_meeting_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await claw_meeting_routes.claw_meetings(_meeting_request())
    assert response.status_code == 200
    assert_silent(caplog, log)


async def test_meeting_create_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(create=broken)
    _patch_meeting(monkeypatch, store)
    monkeypatch.setattr(
        claw_meeting_routes, "_body",
        returns({"title": "점검 회의", "mode": "record"}))
    log = claw_meeting_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await claw_meeting_routes.claw_meetings(
            _meeting_request(method="POST"))
    assert _answer(response) == (503, "meeting_records_unavailable")
    entry = only_entry(
        caplog, log, event="claw_meeting_routes", stage="meeting_create")
    assert entry["at"].endswith(":broken")


async def test_meeting_detail_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(load=broken)
    _patch_meeting(monkeypatch, store)
    log = claw_meeting_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await claw_meeting_routes.claw_meeting_detail(
            _meeting_request())
    assert _answer(response) == (503, "meeting_records_unavailable")
    entry = only_entry(
        caplog, log, event="claw_meeting_routes", stage="meeting_detail")
    assert entry["at"].endswith(":broken")


async def test_meeting_detail_missing_is_silent(monkeypatch, caplog):
    store = SimpleNamespace(load=returns(None))
    _patch_meeting(monkeypatch, store)
    log = claw_meeting_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await claw_meeting_routes.claw_meeting_detail(
            _meeting_request())
    assert _answer(response) == (404, "meeting_not_found")
    assert_silent(caplog, log)


async def test_meeting_detail_trash_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(trash=broken)
    _patch_meeting(monkeypatch, store)
    log = claw_meeting_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await claw_meeting_routes.claw_meeting_detail(
            _meeting_request(method="DELETE"))
    assert _answer(response) == (503, "meeting_records_unavailable")
    entry = only_entry(
        caplog, log, event="claw_meeting_routes",
        stage="meeting_detail_get_trashed")
    assert entry["at"].endswith(":broken")


async def test_meeting_detail_rename_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(rename=broken)
    _patch_meeting(monkeypatch, store)
    monkeypatch.setattr(
        claw_meeting_routes, "_body", returns({"title": "새 제목"}))
    log = claw_meeting_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await claw_meeting_routes.claw_meeting_detail(
            _meeting_request(method="PATCH"))
    assert _answer(response) == (503, "meeting_records_unavailable")
    entry = only_entry(
        caplog, log, event="claw_meeting_routes",
        stage="meeting_detail_rename")
    assert entry["at"].endswith(":broken")
