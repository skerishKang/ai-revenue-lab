"""#10034 chat batch 20: 사용자 흐름에 가까운 열 곳의 삼킨 실패가 종류와 자리를 남긴다.

열 곳 모두 응답·반환값은 그대로다. 실패 경로는 예외 종류와 자리를 한 줄 남기고
(메시지는 남기지 않는다), 정상 경로는 한 줄도 남기지 않는다.
"""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

from app import calendar_routes
from app.calendar_contracts import CalendarAppointment, CalendarWorkLog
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

pytestmark = pytest.mark.asyncio


def _answer(response):
    """(status, first nested error code) of a JSON response."""
    payload = json.loads(response.body)
    error = payload.get("error")
    code = error.get("code") if isinstance(error, dict) else error
    return response.status_code, code


def _patch_calendar(monkeypatch, store):
    monkeypatch.setattr(calendar_routes, "_require_owner", returns_value(USER))
    monkeypatch.setattr(
        calendar_routes, "_get_calendar_store", returns_value(store))
    monkeypatch.setattr(
        calendar_routes, "_resolve_memory_workspace", returns(WORKSPACE))


def _request(query=None, *, method="GET", body=b"", path_params=None):
    return request_stub(
        method=method, query_params=query or {}, body=body,
        headers={"content-type": "application/json"},
        path_params=path_params or {},
        state=SimpleNamespace(history_store=None, claw_automation_store=None))


def _appointment():
    return CalendarAppointment.create(
        workspace_id=WORKSPACE, owner_id=USER,
        appointment_type="date_only", title="점검", date_val="2026-12-20")


def _work_log():
    return CalendarWorkLog.create(
        workspace_id=WORKSPACE, owner_id=USER,
        date_val="2026-12-20", title="점검")


# --- calendar_work_logs_list: 휴지통 페이지와 일반 목록 -----------------------------

async def test_work_logs_list_trashed_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(list_trashed_work_logs_page=broken)
    _patch_calendar(monkeypatch, store)
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await calendar_routes.calendar_work_logs_list(
            _request({"trashed": "1"}))
    assert _answer(response) == (500, "work_log_list_failed")
    entry = only_entry(
        caplog, log, event="calendar_routes",
        stage="calendar_work_logs_list_trashed")
    assert entry["at"].endswith(":broken")


async def test_work_logs_list_trashed_empty_is_silent(monkeypatch, caplog):
    store = SimpleNamespace(
        list_trashed_work_logs_page=returns(([], None)))
    _patch_calendar(monkeypatch, store)
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await calendar_routes.calendar_work_logs_list(
            _request({"trashed": "1"}))
    assert response.status_code == 200
    assert_silent(caplog, log)


async def test_work_logs_list_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(list_work_logs=broken)
    _patch_calendar(monkeypatch, store)
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await calendar_routes.calendar_work_logs_list(_request())
    assert _answer(response) == (500, "work_log_list_failed")
    entry = only_entry(
        caplog, log, event="calendar_routes", stage="calendar_work_logs_list")
    assert entry["at"].endswith(":broken")


async def test_work_logs_list_empty_is_silent(monkeypatch, caplog):
    store = SimpleNamespace(list_work_logs=returns([]))
    _patch_calendar(monkeypatch, store)
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await calendar_routes.calendar_work_logs_list(_request())
    assert response.status_code == 200
    assert_silent(caplog, log)


# --- calendar_appointments_create / list ------------------------------------------

async def test_appointments_create_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(add_appointment=broken)
    _patch_calendar(monkeypatch, store)
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await calendar_routes.calendar_appointments_create(
            _request(
                method="POST",
                body=json.dumps({
                    "appointment_type": "date_only",
                    "title": "점검", "date": "2026-12-20",
                }).encode()))
    assert _answer(response) == (500, "appointment_creation_failed")
    entry = only_entry(
        caplog, log, event="calendar_routes",
        stage="calendar_appointments_create")
    assert entry["at"].endswith(":broken")


async def test_appointments_list_trashed_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(list_trashed_appointments_page=broken)
    _patch_calendar(monkeypatch, store)
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await calendar_routes.calendar_appointments_list(
            _request({"trashed": "1"}))
    assert _answer(response) == (500, "appointment_list_failed")
    entry = only_entry(
        caplog, log, event="calendar_routes",
        stage="calendar_appointments_list_trashed")
    assert entry["at"].endswith(":broken")


async def test_appointments_list_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(list_appointments=broken)
    _patch_calendar(monkeypatch, store)
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await calendar_routes.calendar_appointments_list(_request())
    assert _answer(response) == (500, "appointment_list_failed")
    entry = only_entry(
        caplog, log, event="calendar_routes",
        stage="calendar_appointments_list")
    assert entry["at"].endswith(":broken")


async def test_appointments_list_empty_is_silent(monkeypatch, caplog):
    store = SimpleNamespace(list_appointments=returns([]))
    _patch_calendar(monkeypatch, store)
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await calendar_routes.calendar_appointments_list(_request())
    assert response.status_code == 200
    assert_silent(caplog, log)


# --- calendar_appointment_manage / calendar_work_log_manage -----------------------

async def test_appointment_manage_failure_logs(monkeypatch, caplog):
    existing = _appointment()
    store = SimpleNamespace(
        get_appointment=returns(existing), update_appointment=broken)
    _patch_calendar(monkeypatch, store)
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await calendar_routes.calendar_appointment_manage(
            _request(
                method="PATCH",
                path_params={"appointment_id": existing.appointment_id},
                body=json.dumps({"title": "새 제목"}).encode()))
    assert _answer(response) == (500, "appointment_mutation_failed")
    entry = only_entry(
        caplog, log, event="calendar_routes",
        stage="calendar_appointment_manage")
    assert entry["at"].endswith(":broken")


async def test_appointment_manage_missing_is_silent(monkeypatch, caplog):
    store = SimpleNamespace(
        get_appointment=returns(None), update_appointment=broken)
    _patch_calendar(monkeypatch, store)
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await calendar_routes.calendar_appointment_manage(
            _request(
                method="PATCH",
                path_params={"appointment_id": "apt_synthetic"},
                body=json.dumps({"title": "새 제목"}).encode()))
    assert _answer(response) == (404, "appointment_not_found")
    assert_silent(caplog, log)


async def test_work_log_manage_failure_logs(monkeypatch, caplog):
    existing = _work_log()
    store = SimpleNamespace(
        get_work_log=returns(existing), update_work_log=broken)
    _patch_calendar(monkeypatch, store)
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await calendar_routes.calendar_work_log_manage(
            _request(
                method="PATCH",
                path_params={"log_id": existing.log_id},
                body=json.dumps({"title": "새 제목"}).encode()))
    assert _answer(response) == (500, "work_log_mutation_failed")
    entry = only_entry(
        caplog, log, event="calendar_routes", stage="calendar_work_log_manage")
    assert entry["at"].endswith(":broken")


async def test_work_log_manage_missing_is_silent(monkeypatch, caplog):
    store = SimpleNamespace(
        get_work_log=returns(None), update_work_log=broken)
    _patch_calendar(monkeypatch, store)
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await calendar_routes.calendar_work_log_manage(
            _request(
                method="PATCH",
                path_params={"log_id": "log_synthetic"},
                body=json.dumps({"title": "새 제목"}).encode()))
    assert _answer(response) == (404, "work_log_not_found")
    assert_silent(caplog, log)


# --- _calendar_completion: 완료 상태 저장 ------------------------------------------

async def test_calendar_completion_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(
        find_appointment_owner=returns(USER),
        set_appointment_completed=broken)
    _patch_calendar(monkeypatch, store)
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await calendar_routes.calendar_appointment_completion(
            _request(
                method="POST",
                path_params={"appointment_id": "apt_synthetic"},
                body=json.dumps({"completed": True}).encode()))
    assert _answer(response) == (500, "completion_mutation_failed")
    entry = only_entry(
        caplog, log, event="calendar_routes", stage="calendar_completion")
    assert entry["at"].endswith(":broken")


async def test_calendar_completion_missing_is_silent(monkeypatch, caplog):
    store = SimpleNamespace(
        find_appointment_owner=returns(None),
        set_appointment_completed=broken)
    _patch_calendar(monkeypatch, store)
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await calendar_routes.calendar_appointment_completion(
            _request(
                method="POST",
                path_params={"appointment_id": "apt_synthetic"},
                body=json.dumps({"completed": True}).encode()))
    assert _answer(response) == (404, "appointment_not_found")
    assert_silent(caplog, log)


# --- calendar_appointment_restore: 휴지통 조회와 되살리기 ----------------------------

async def test_appointment_restore_lookup_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(
        get_trashed_appointment=broken, restore_appointment=returns(True),
        unmark_appointment_purging=returns(True))
    _patch_calendar(monkeypatch, store)
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await calendar_routes.calendar_appointment_restore(
            _request(
                method="POST",
                path_params={"appointment_id": "apt_synthetic"}))
    assert _answer(response) == (500, "appointment_mutation_failed")
    entry = only_entry(
        caplog, log, event="calendar_routes",
        stage="appointment_restore_get_trashed")
    assert entry["at"].endswith(":broken")


async def test_appointment_restore_failure_logs(monkeypatch, caplog):
    trashed = SimpleNamespace(
        purging_at=None, deleted_at="2026-12-19T00:00:00Z")
    store = SimpleNamespace(
        get_trashed_appointment=returns(trashed),
        restore_appointment=broken,
        unmark_appointment_purging=returns(True))
    _patch_calendar(monkeypatch, store)
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await calendar_routes.calendar_appointment_restore(
            _request(
                method="POST",
                path_params={"appointment_id": "apt_synthetic"}))
    assert _answer(response) == (500, "appointment_mutation_failed")
    entry = only_entry(
        caplog, log, event="calendar_routes", stage="appointment_restore")
    assert entry["at"].endswith(":broken")


async def test_appointment_restore_missing_is_silent(monkeypatch, caplog):
    store = SimpleNamespace(
        get_trashed_appointment=returns(None),
        restore_appointment=broken,
        unmark_appointment_purging=returns(True))
    _patch_calendar(monkeypatch, store)
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await calendar_routes.calendar_appointment_restore(
            _request(
                method="POST",
                path_params={"appointment_id": "apt_synthetic"}))
    assert _answer(response) == (404, "appointment_not_found")
    assert_silent(caplog, log)
