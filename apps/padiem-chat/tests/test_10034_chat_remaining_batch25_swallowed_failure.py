"""#10034 chat batch 25: 사용자 흐름에 가까운 열 곳의 삼킨 실패가 종류와 자리를 남긴다.

열 곳 모두 응답·반환값은 그대로다. 실패 경로는 예외 종류와 자리를 한 줄 남기고
(메시지는 남기지 않는다), 정상 경로는 한 줄도 남기지 않는다.
"""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

from app import document_convert_routes as convert
from app import drive_case_folder_routes as drive
from app import project_routes as projects
from _support.swallowed_failure_evidence import (
    assert_silent,
    broken,
    only_entry,
    request_stub,
    returns,
)

USER = "usr_" + "a" * 32
PROJECT_ID = "proj_" + "a" * 32
JOB_ID = "dcj_" + "a" * 32
ITEM_ID = "dci_" + "a" * 32

pytestmark = pytest.mark.asyncio


def _answer(response):
    payload = json.loads(response.body)
    error = payload.get("error")
    code = error.get("code") if isinstance(error, dict) else error
    return response.status_code, code


def _job():
    return SimpleNamespace(
        id=JOB_ID, mode="fast", public_dict=lambda: {"id": JOB_ID})


def _item(**overrides):
    values = dict(
        id=ITEM_ID, job_id=JOB_ID, name="a.pdf", original_key="orig",
        markdown_key="md", status="working", public_dict=lambda: {"id": ITEM_ID})
    values.update(overrides)
    return SimpleNamespace(**values)


def _request(**kwargs):
    return request_stub(state=SimpleNamespace(), **kwargs)


# --- document_convert_routes: _run_conversion -------------------------------------

def _patch_conversion(monkeypatch):
    result = SimpleNamespace(
        markdown="hello", page_count=1, public_dict=lambda: {"pages": 1})
    monkeypatch.setattr(
        convert, "_r2_call",
        returns(SimpleNamespace(body=b"", arrayBuffer=None)))
    monkeypatch.setattr(convert, "_object_bytes", returns(b"payload"))
    monkeypatch.setattr(convert, "_has_no_readable_text", lambda result: False)
    monkeypatch.setattr(
        convert, "convert_pdf_to_markdown", lambda **kwargs: result)
    monkeypatch.setattr(convert, "markdown_object_key", lambda *a: "md-key")


async def test_run_conversion_complete_item_failure_logs(monkeypatch, caplog):
    ledger = SimpleNamespace(complete_item=broken, refresh_job=returns(None))
    _patch_conversion(monkeypatch)
    log = convert._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        await convert._run_conversion(ledger, object(), USER, _item(), _job())
    entry = only_entry(
        caplog, log, event="document_convert_routes",
        stage="run_conversion_complete_item")
    assert entry["at"].endswith(":broken")


async def test_run_conversion_complete_item_success_is_silent(
        monkeypatch, caplog):
    ledger = SimpleNamespace(complete_item=returns(None), refresh_job=returns(None))
    _patch_conversion(monkeypatch)
    log = convert._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        await convert._run_conversion(ledger, object(), USER, _item(), _job())
    assert_silent(caplog, log)


async def test_run_conversion_refresh_job_failure_logs(monkeypatch, caplog):
    ledger = SimpleNamespace(complete_item=returns(None), refresh_job=broken)
    _patch_conversion(monkeypatch)
    log = convert._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        await convert._run_conversion(ledger, object(), USER, _item(), _job())
    entry = only_entry(
        caplog, log, event="document_convert_routes",
        stage="run_conversion_refresh_job")
    assert entry["at"].endswith(":broken")


# --- document_convert_routes: _record_stopped_run ---------------------------------

def _run(ledger):
    return SimpleNamespace(
        ledger=ledger, user_id=USER, item=_item(), job=_job(),
        refund_quota=None)


async def test_record_stopped_run_failure_logs(caplog):
    ledger = SimpleNamespace(get_item=broken)
    log = convert._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        await convert._record_stopped_run(_run(ledger))
    entry = only_entry(
        caplog, log, event="document_convert_routes",
        stage="record_stopped_run")
    assert entry["at"].endswith(":broken")


async def test_record_stopped_run_missing_is_silent(caplog):
    ledger = SimpleNamespace(get_item=returns(None))
    log = convert._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        await convert._record_stopped_run(_run(ledger))
    assert_silent(caplog, log)


# --- document_convert_routes: _release_run_claim ----------------------------------

async def test_release_run_claim_failure_logs(caplog):
    ledger = SimpleNamespace(release_item_run=broken)
    log = convert._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        await convert._release_run_claim(ledger, USER, _item(), _item())
    entry = only_entry(
        caplog, log, event="document_convert_routes",
        stage="release_run_claim")
    assert entry["at"].endswith(":broken")


async def test_release_run_claim_success_is_silent(caplog):
    ledger = SimpleNamespace(release_item_run=returns(None))
    log = convert._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        await convert._release_run_claim(ledger, USER, _item(), _item())
    assert_silent(caplog, log)


# --- document_convert_routes: convert_item_review ---------------------------------

def _patch_review(monkeypatch, ledger):
    async def resolve_item(request):
        return USER, ledger, object(), _item(), _job(), None

    monkeypatch.setattr(convert, "_resolve_item", resolve_item)


async def test_convert_item_review_failure_logs(monkeypatch, caplog):
    ledger = SimpleNamespace(set_item_status=broken)
    _patch_review(monkeypatch, ledger)
    log = convert._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await convert.convert_item_review(
            _request(path_params={"item_id": ITEM_ID}))
    assert _answer(response) == (503, "document_convert_unavailable")
    entry = only_entry(
        caplog, log, event="document_convert_routes",
        stage="convert_item_review")
    assert entry["at"].endswith(":broken")


async def test_convert_item_review_success_is_silent(monkeypatch, caplog):
    updated = SimpleNamespace(public_dict=lambda: {"id": ITEM_ID})
    ledger = SimpleNamespace(
        set_item_status=returns(updated), refresh_job=returns(None))
    _patch_review(monkeypatch, ledger)
    log = convert._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await convert.convert_item_review(
            _request(path_params={"item_id": ITEM_ID}))
    assert response.status_code == 200
    assert_silent(caplog, log)


# --- document_convert_routes: _stream_object --------------------------------------

async def test_stream_object_get_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(convert, "_r2_call", broken)
    log = convert._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await convert._stream_object(object(), "key", "text/plain", {})
    assert _answer(response) == (503, "document_convert_unavailable")
    entry = only_entry(
        caplog, log, event="document_convert_routes",
        stage="stream_object_get")
    assert entry["at"].endswith(":broken")


async def test_stream_object_missing_is_silent(monkeypatch, caplog):
    monkeypatch.setattr(convert, "_r2_call", returns(None))
    log = convert._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await convert._stream_object(object(), "key", "text/plain", {})
    assert _answer(response) == (404, "document_convert_not_found")
    assert_silent(caplog, log)


# --- document_convert_routes: convert_job_archive ---------------------------------

class _Query:
    def getlist(self, name):
        return []


def _patch_archive(monkeypatch, ledger):
    async def resolve_job(request):
        return USER, ledger, object(), _job(), None

    monkeypatch.setattr(convert, "_resolve_job", resolve_job)


def _archive_request():
    return request_stub(
        state=SimpleNamespace(), query_params=_Query(),
        path_params={"job_id": JOB_ID})


async def test_convert_job_archive_list_failure_logs(monkeypatch, caplog):
    ledger = SimpleNamespace(list_items=broken)
    _patch_archive(monkeypatch, ledger)
    log = convert._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await convert.convert_job_archive(_archive_request())
    assert _answer(response) == (503, "document_convert_unavailable")
    entry = only_entry(
        caplog, log, event="document_convert_routes",
        stage="convert_job_archive_list_items")
    assert entry["at"].endswith(":broken")


async def test_convert_job_archive_empty_is_silent(monkeypatch, caplog):
    ledger = SimpleNamespace(list_items=returns([]))
    _patch_archive(monkeypatch, ledger)
    log = convert._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await convert.convert_job_archive(_archive_request())
    assert _answer(response) == (404, "document_convert_not_found")
    assert_silent(caplog, log)


async def test_convert_job_archive_bundle_failure_logs(monkeypatch, caplog):
    ledger = SimpleNamespace(list_items=returns([_item(markdown_key="md-key")]))
    _patch_archive(monkeypatch, ledger)
    monkeypatch.setattr(convert, "_r2_call", broken)
    log = convert._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await convert.convert_job_archive(_archive_request())
    assert _answer(response) == (503, "document_convert_unavailable")
    entry = only_entry(
        caplog, log, event="document_convert_routes",
        stage="convert_job_archive_bundle")
    assert entry["at"].endswith(":broken")


async def test_convert_job_archive_bundle_success_is_silent(monkeypatch, caplog):
    obj = SimpleNamespace(body=b"%PDF", arrayBuffer=None)
    item = _item(
        markdown_key="md-key", name="a.pdf", page_count=1,
        character_count=1, status="ready",
        report=None, public_dict=lambda: {"id": ITEM_ID})
    ledger = SimpleNamespace(list_items=returns([item]))
    _patch_archive(monkeypatch, ledger)
    monkeypatch.setattr(convert, "_r2_call", returns(obj))
    monkeypatch.setattr(convert, "_object_bytes", returns(b"# hi"))
    log = convert._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await convert.convert_job_archive(_archive_request())
    assert response.status_code == 200
    assert_silent(caplog, log)


# --- project_routes: projects_collection ------------------------------------------

def _project_request():
    return request_stub(
        method="POST", state=SimpleNamespace(history_store=None),
        headers={"content-type": "application/json"},
        body=b'{"name": "alpha", "instructions": ""}')


async def test_project_create_failure_logs(monkeypatch, caplog):
    request = _project_request()
    request.app.state.history_store = SimpleNamespace(create_project=broken)
    monkeypatch.setattr(projects, "auth_ready", lambda request: True)
    monkeypatch.setattr(projects, "current_user_id", lambda request: USER)
    log = projects._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await projects.projects_collection(request)
    assert _answer(response) == (503, "projects_unavailable")
    entry = only_entry(
        caplog, log, event="project_routes", stage="project_create")
    assert entry["at"].endswith(":broken")


async def test_project_create_success_is_silent(monkeypatch, caplog):
    created = SimpleNamespace(public_dict=lambda: {"id": PROJECT_ID})
    request = _project_request()
    request.app.state.history_store = SimpleNamespace(
        create_project=returns(created))
    monkeypatch.setattr(projects, "auth_ready", lambda request: True)
    monkeypatch.setattr(projects, "current_user_id", lambda request: USER)
    log = projects._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await projects.projects_collection(request)
    assert response.status_code == 201
    assert_silent(caplog, log)


# --- drive_case_folder_routes: drive_case_folder_status ---------------------------

def _patch_drive(monkeypatch, client):
    async def resolve_context(request):
        return USER, PROJECT_ID, "ws", client, None

    monkeypatch.setattr(drive, "_resolve_context", resolve_context)


def _drive_request():
    return request_stub(
        state=SimpleNamespace(), path_params={"project_id": PROJECT_ID})


async def test_drive_case_folder_status_failure_logs(monkeypatch, caplog):
    _patch_drive(monkeypatch, SimpleNamespace(status=broken))
    log = drive._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await drive.drive_case_folder_status(_drive_request())
    assert _answer(response) == (502, "drive_case_folder_failed")
    entry = only_entry(
        caplog, log, event="drive_case_folder_routes",
        stage="drive_case_folder_status")
    assert entry["at"].endswith(":broken")


async def test_drive_case_folder_status_success_is_silent(monkeypatch, caplog):
    body = {"configured": True, "space_kind": "shared", "updated_at": None}
    _patch_drive(monkeypatch, SimpleNamespace(status=returns(body)))
    log = drive._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await drive.drive_case_folder_status(_drive_request())
    assert response.status_code == 200
    assert_silent(caplog, log)
