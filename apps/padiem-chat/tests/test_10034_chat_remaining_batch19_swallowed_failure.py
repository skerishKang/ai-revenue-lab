"""#10034 chat batch 19: 사용자 흐름에 가까운 열 곳의 삼킨 실패가 종류와 자리를 남긴다.

열 곳 모두 응답·반환값은 그대로다. 실패 경로는 예외 종류와 자리를 한 줄 남기고
(메시지는 남기지 않는다), 정상 경로는 한 줄도 남기지 않는다.
"""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

from app import calendar_routes
from app import project_file_routes
from _support.swallowed_failure_evidence import (
    assert_silent,
    broken,
    only_entry,
    request_stub,
    returns,
    returns_value,
)

USER = "usr_" + "a" * 32
PID = "proj_" + "a" * 32
FID = "file_" + "a" * 32

pytestmark = pytest.mark.asyncio


def _answer(response):
    """(status, first nested error code) of a JSON response."""
    payload = json.loads(response.body)
    error = payload.get("error")
    code = error.get("code") if isinstance(error, dict) else error
    return response.status_code, code


# --- project_file_routes: 원본 내려받기·영구 삭제·상세 읽기/덮어쓰기/삭제 -------------

def _patch_project_identity(monkeypatch):
    monkeypatch.setattr(
        project_file_routes, "_identity", returns((USER, PID, None)))
    monkeypatch.setattr(
        project_file_routes, "validate_file_id", lambda value: value)


def _file_record(media_type="text/plain", doc_kind=""):
    return SimpleNamespace(
        media_type=media_type, doc_kind=doc_kind, content_text="hello",
        deleted_at=None, purging_at=None,
        public_dict=lambda: {"id": FID, "name": "note.txt"})


def _file_request(store, *, method="GET", body=b"", headers=None):
    return request_stub(
        method=method, headers=headers or {}, body=body,
        path_params={"file_id": FID},
        state=SimpleNamespace(
            project_file_store=store, workspace_document_store=None))


async def test_project_file_original_failure_logs(monkeypatch, caplog):
    _patch_project_identity(monkeypatch)
    store = SimpleNamespace(get_file=returns(_file_record("image/png")))
    monkeypatch.setattr(project_file_routes, "_r2_call", broken)
    request = request_stub(
        path_params={"file_id": FID},
        state=SimpleNamespace(
            project_file_store=store,
            workspace_document_store=SimpleNamespace(r2_bucket=object())))
    log = project_file_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await project_file_routes.project_file_original(request)
    assert _answer(response) == (503, "project_files_unavailable")
    entry = only_entry(
        caplog, log, event="project_file_routes", stage="project_file_original")
    assert entry["at"].endswith(":broken")


async def test_project_file_original_missing_is_silent(monkeypatch, caplog):
    _patch_project_identity(monkeypatch)
    store = SimpleNamespace(get_file=returns(None))
    monkeypatch.setattr(project_file_routes, "_r2_call", broken)
    request = request_stub(
        path_params={"file_id": FID},
        state=SimpleNamespace(
            project_file_store=store,
            workspace_document_store=SimpleNamespace(r2_bucket=object())))
    log = project_file_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await project_file_routes.project_file_original(request)
    assert _answer(response) == (404, "project_file_not_found")
    assert_silent(caplog, log)


async def test_project_file_permanent_delete_failure_logs(monkeypatch, caplog):
    _patch_project_identity(monkeypatch)
    store = SimpleNamespace(
        get_trashed_file=returns(_file_record("text/plain")),
        purge_file=broken)
    request = _file_request(store, method="DELETE")
    log = project_file_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await project_file_routes.project_file_permanent_delete(request)
    assert _answer(response) == (503, "project_files_unavailable")
    entry = only_entry(
        caplog, log, event="project_file_routes",
        stage="project_file_permanent_delete")
    assert entry["at"].endswith(":broken")


async def test_project_file_permanent_delete_missing_is_silent(monkeypatch, caplog):
    _patch_project_identity(monkeypatch)
    store = SimpleNamespace(
        get_trashed_file=returns(None), purge_file=returns(True))
    request = _file_request(store, method="DELETE")
    log = project_file_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await project_file_routes.project_file_permanent_delete(request)
    assert _answer(response) == (404, "project_file_not_found")
    assert_silent(caplog, log)


async def test_project_file_detail_read_failure_logs(monkeypatch, caplog):
    _patch_project_identity(monkeypatch)
    store = SimpleNamespace(get_file=broken)
    log = project_file_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await project_file_routes.project_file_detail(
            _file_request(store, method="GET"))
    assert _answer(response) == (503, "project_files_unavailable")
    entry = only_entry(
        caplog, log, event="project_file_routes",
        stage="project_file_detail_read")
    assert entry["at"].endswith(":broken")


async def test_project_file_detail_read_missing_is_silent(monkeypatch, caplog):
    _patch_project_identity(monkeypatch)
    store = SimpleNamespace(get_file=returns(None))
    log = project_file_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await project_file_routes.project_file_detail(
            _file_request(store, method="GET"))
    assert _answer(response) == (404, "project_file_not_found")
    assert_silent(caplog, log)


async def test_project_file_detail_update_failure_logs(monkeypatch, caplog):
    _patch_project_identity(monkeypatch)
    store = SimpleNamespace(
        get_file=returns(_file_record("text/plain")), replace_text=broken)
    request = _file_request(
        store, method="PUT",
        headers={"content-type": "application/json"},
        body=json.dumps({"text": "new body"}).encode())
    log = project_file_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await project_file_routes.project_file_detail(request)
    assert _answer(response) == (503, "project_files_unavailable")
    entry = only_entry(
        caplog, log, event="project_file_routes",
        stage="project_file_detail_update")
    assert entry["at"].endswith(":broken")


async def test_project_file_detail_delete_failure_logs(monkeypatch, caplog):
    _patch_project_identity(monkeypatch)
    store = SimpleNamespace(
        get_file=returns(_file_record("text/plain")), trash_file=broken)
    request = _file_request(store, method="DELETE")
    log = project_file_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await project_file_routes.project_file_detail(request)
    assert _answer(response) == (503, "project_files_unavailable")
    entry = only_entry(
        caplog, log, event="project_file_routes", stage="project_file_delete")
    assert entry["at"].endswith(":broken")


async def test_project_file_detail_delete_missing_is_silent(monkeypatch, caplog):
    _patch_project_identity(monkeypatch)
    store = SimpleNamespace(
        get_file=returns(None), trash_file=returns(True))
    request = _file_request(store, method="DELETE")
    log = project_file_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await project_file_routes.project_file_detail(request)
    assert _answer(response) == (404, "project_file_not_found")
    assert_silent(caplog, log)


# --- calendar_routes: 오늘·다가오는 일정·항목 범위·항목 상세·업무 기록 생성 ----------

def _patch_calendar(monkeypatch, store):
    monkeypatch.setattr(
        calendar_routes, "_require_owner", returns_value(USER))
    monkeypatch.setattr(
        calendar_routes, "_get_calendar_store", returns_value(store))
    monkeypatch.setattr(
        calendar_routes, "_resolve_memory_workspace", returns("ws_synthetic"))


def _calendar_request(query=None, *, method="GET", body=b"", path_params=None):
    return request_stub(
        method=method, query_params=query or {}, body=body,
        headers={"content-type": "application/json"},
        path_params=path_params or {},
        state=SimpleNamespace(history_store=None, claw_automation_store=None))


async def test_calendar_today_failure_logs(monkeypatch, caplog):
    _patch_calendar(monkeypatch, object())
    monkeypatch.setattr(calendar_routes, "build_today_projection", broken)
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await calendar_routes.calendar_today(
            _calendar_request({"timezone": "Asia/Seoul"}))
    assert _answer(response) == (500, "projection_failed")
    entry = only_entry(
        caplog, log, event="calendar_routes", stage="calendar_today")
    assert entry["at"].endswith(":broken")


async def test_calendar_upcoming_failure_logs(monkeypatch, caplog):
    _patch_calendar(monkeypatch, object())
    monkeypatch.setattr(calendar_routes, "build_upcoming_projection", broken)
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await calendar_routes.calendar_upcoming(
            _calendar_request({"timezone": "Asia/Seoul"}))
    assert _answer(response) == (500, "projection_failed")
    entry = only_entry(
        caplog, log, event="calendar_routes", stage="calendar_upcoming")
    assert entry["at"].endswith(":broken")


async def test_calendar_items_failure_logs(monkeypatch, caplog):
    _patch_calendar(monkeypatch, object())
    monkeypatch.setattr(calendar_routes, "build_range_projection", broken)
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await calendar_routes.calendar_items(
            _calendar_request({
                "timezone": "Asia/Seoul",
                "start_date": "2026-12-01", "end_date": "2026-12-31",
            }))
    assert _answer(response) == (500, "projection_failed")
    entry = only_entry(
        caplog, log, event="calendar_routes", stage="calendar_items")
    assert entry["at"].endswith(":broken")


async def test_calendar_item_detail_failure_logs(monkeypatch, caplog):
    _patch_calendar(monkeypatch, object())
    monkeypatch.setattr(calendar_routes, "build_item_detail_projection", broken)
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await calendar_routes.calendar_item_detail(
            _calendar_request(
                {"timezone": "Asia/Seoul"},
                path_params={"calendar_item_id": "cal_synthetic"}))
    assert _answer(response) == (500, "detail_read_failed")
    entry = only_entry(
        caplog, log, event="calendar_routes", stage="calendar_item_detail")
    assert entry["at"].endswith(":broken")


async def test_calendar_work_logs_create_failure_logs(monkeypatch, caplog):
    _patch_calendar(monkeypatch, SimpleNamespace(add_work_log=broken))
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await calendar_routes.calendar_work_logs_create(
            _calendar_request(
                method="POST",
                body=json.dumps({
                    "date": "2026-12-20", "title": "점검",
                }).encode()))
    assert _answer(response) == (500, "work_log_creation_failed")
    entry = only_entry(
        caplog, log, event="calendar_routes",
        stage="calendar_work_logs_create")
    assert entry["at"].endswith(":broken")
