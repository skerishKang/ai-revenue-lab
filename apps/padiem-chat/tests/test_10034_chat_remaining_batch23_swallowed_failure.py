"""#10034 chat batch 23: 사용자 흐름에 가까운 열 곳의 삼킨 실패가 종류와 자리를 남긴다.

열 곳 모두 응답·반환값은 그대로다. 실패 경로는 예외 종류와 자리를 한 줄 남기고
(메시지는 남기지 않는다), 정상 경로는 한 줄도 남기지 않는다.
"""
from __future__ import annotations

import io
import json
import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from app import document_convert_routes as routes
from _support.swallowed_failure_evidence import (
    assert_silent,
    broken,
    only_entry,
    request_stub,
    returns,
)

USER = "usr_" + "a" * 32
JOB_ID = "dcj_" + "a" * 32
ITEM_ID = "dci_" + "a" * 32

pytestmark = pytest.mark.asyncio


def _answer(response):
    payload = json.loads(response.body)
    error = payload.get("error")
    code = error.get("code") if isinstance(error, dict) else error
    return response.status_code, code


def _request(*, method="GET", query=None, path_params=None, headers=None, body=b""):
    return request_stub(
        method=method, query_params=query or {}, path_params=path_params or {},
        headers=headers or {"content-type": "application/json"}, body=body,
        state=SimpleNamespace(pdfmd_com2_ready=True))


def _patch_identity(monkeypatch, ledger, bucket=None):
    async def identity(request):
        return USER, ledger, bucket if bucket is not None else object(), None

    monkeypatch.setattr(routes, "_identity", identity)


def _job():
    return SimpleNamespace(
        id=JOB_ID, public_dict=lambda: {"id": JOB_ID})


def _item():
    return SimpleNamespace(
        id=ITEM_ID, job_id=JOB_ID, status="ready", markdown_key=None,
        page_count=1, public_dict=lambda: {"id": ITEM_ID})


# --- convert_jobs_collection: 목록과 새 작업 --------------------------------------

async def test_convert_jobs_list_failure_logs(monkeypatch, caplog):
    ledger = SimpleNamespace(list_jobs=broken)
    _patch_identity(monkeypatch, ledger)
    log = routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await routes.convert_jobs_collection(_request())
    assert _answer(response) == (503, "document_convert_unavailable")
    entry = only_entry(
        caplog, log, event="document_convert_routes", stage="convert_jobs_list")
    assert entry["at"].endswith(":broken")


async def test_convert_jobs_list_empty_is_silent(monkeypatch, caplog):
    ledger = SimpleNamespace(list_jobs=returns([]))
    _patch_identity(monkeypatch, ledger)
    log = routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await routes.convert_jobs_collection(_request())
    assert response.status_code == 200
    assert_silent(caplog, log)


async def test_convert_job_create_failure_logs(monkeypatch, caplog):
    ledger = SimpleNamespace(create_job=broken)
    _patch_identity(monkeypatch, ledger)
    log = routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await routes.convert_jobs_collection(
            _request(method="POST", body=b'{"mode": "fast"}'))
    assert _answer(response) == (503, "document_convert_unavailable")
    entry = only_entry(
        caplog, log, event="document_convert_routes", stage="convert_job_create")
    assert entry["at"].endswith(":broken")


# --- _resolve_job / _resolve_item -------------------------------------------------

async def test_resolve_job_failure_logs(monkeypatch, caplog):
    ledger = SimpleNamespace(get_job=broken)
    _patch_identity(monkeypatch, ledger)
    log = routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        result = await routes._resolve_job(
            _request(path_params={"job_id": JOB_ID}))
    assert result[0] is None and result[4] is not None
    assert _answer(result[4]) == (503, "document_convert_unavailable")
    entry = only_entry(
        caplog, log, event="document_convert_routes", stage="resolve_job")
    assert entry["at"].endswith(":broken")


async def test_resolve_job_missing_is_silent(monkeypatch, caplog):
    ledger = SimpleNamespace(get_job=returns(None))
    _patch_identity(monkeypatch, ledger)
    log = routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        result = await routes._resolve_job(
            _request(path_params={"job_id": JOB_ID}))
    assert result[4] is not None
    assert_silent(caplog, log)


async def test_resolve_item_get_item_failure_logs(monkeypatch, caplog):
    ledger = SimpleNamespace(get_item=broken)
    _patch_identity(monkeypatch, ledger)
    log = routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        result = await routes._resolve_item(
            _request(path_params={"item_id": ITEM_ID}))
    assert result[0] is None and result[5] is not None
    entry = only_entry(
        caplog, log, event="document_convert_routes",
        stage="resolve_item_get_item")
    assert entry["at"].endswith(":broken")


async def test_resolve_item_get_job_failure_logs(monkeypatch, caplog):
    ledger = SimpleNamespace(get_item=returns(_item()), get_job=broken)
    _patch_identity(monkeypatch, ledger)
    log = routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        result = await routes._resolve_item(
            _request(path_params={"item_id": ITEM_ID}))
    assert result[0] is None and result[5] is not None
    entry = only_entry(
        caplog, log, event="document_convert_routes",
        stage="resolve_item_get_job")
    assert entry["at"].endswith(":broken")


# --- convert_job_files: 파일 추가와 바깥 실패 ---------------------------------------

def _patch_spool(monkeypatch):
    @asynccontextmanager
    async def spool(request, *, max_bytes):
        yield io.BytesIO(b"%PDF-1.4\n")

    monkeypatch.setattr(routes, "open_bounded_spooled_request", spool)


def _upload_request():
    return _request(
        method="POST", path_params={"job_id": JOB_ID},
        headers={
            "content-type": "application/octet-stream",
            "x-padiem-media-type": "application/pdf",
            "x-padiem-filename": "a.pdf",
        })


async def test_convert_job_files_add_item_failure_logs(monkeypatch, caplog):
    ledger = SimpleNamespace(
        get_job=returns(_job()), add_item=broken, refresh_job=returns(None))
    _patch_identity(monkeypatch, ledger)
    _patch_spool(monkeypatch)
    log = routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await routes.convert_job_files(_upload_request())
    assert _answer(response) == (503, "document_convert_unavailable")
    entry = only_entry(
        caplog, log, event="document_convert_routes",
        stage="convert_job_files_add_item")
    assert entry["at"].endswith(":broken")


async def test_convert_job_files_outer_failure_logs(monkeypatch, caplog):
    ledger = SimpleNamespace(
        get_job=returns(_job()), add_item=returns(_item()),
        refresh_job=returns(None))
    _patch_identity(monkeypatch, ledger)

    @asynccontextmanager
    async def spool(request, *, max_bytes):
        raise RuntimeError("synthetic-private-failure-marker")
        yield  # pragma: no cover

    monkeypatch.setattr(routes, "open_bounded_spooled_request", spool)
    log = routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await routes.convert_job_files(_upload_request())
    assert _answer(response) == (503, "document_convert_unavailable")
    entry = only_entry(
        caplog, log, event="document_convert_routes", stage="convert_job_files")
    assert entry["at"].endswith(":spool")


# --- convert_item_run: 실행 점유와 실패 처리 ----------------------------------------

def _run_request():
    return _request(
        method="POST", path_params={"item_id": ITEM_ID})


def _patch_run(monkeypatch, ledger):
    async def resolve_item(request):
        return USER, ledger, object(), _item(), _job(), None

    monkeypatch.setattr(routes, "_resolve_item", resolve_item)


async def test_convert_item_run_claim_failure_logs(monkeypatch, caplog):
    ledger = SimpleNamespace(claim_item_run=broken)
    _patch_run(monkeypatch, ledger)
    log = routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await routes.convert_item_run(_run_request())
    assert _answer(response) == (503, "document_convert_unavailable")
    entry = only_entry(
        caplog, log, event="document_convert_routes",
        stage="convert_item_run_claim")
    assert entry["at"].endswith(":broken")


async def test_run_already_claimed_get_item_failure_logs(caplog):
    ledger = SimpleNamespace(get_item=broken)
    log = routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await routes._run_already_claimed(
            ledger, USER, _item(), _job())
    assert _answer(response) == (503, "document_convert_unavailable")
    entry = only_entry(
        caplog, log, event="document_convert_routes",
        stage="run_already_claimed_get_item")
    assert entry["at"].endswith(":broken")


async def test_fail_refresh_job_failure_logs(caplog):
    ledger = SimpleNamespace(complete_item=broken, refresh_job=broken)
    log = routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await routes._fail(
            ledger, USER, _item(), _job(), "convert_failed", 503)
    assert _answer(response) == (503, "document_convert_unavailable")
    entry = only_entry(
        caplog, log, event="document_convert_routes", stage="fail_refresh_job")
    assert entry["at"].endswith(":broken")
