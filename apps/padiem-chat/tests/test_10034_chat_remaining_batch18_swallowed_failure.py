"""#10034 chat batch 18: 사용자 흐름에 가까운 열 곳의 삼킨 실패가 종류와 자리를 남긴다.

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

from app import conversation_routes
from app import project_file_routes
from padiem_ai_core import pc_tool_limits
from _support.swallowed_failure_evidence import (
    assert_silent,
    broken,
    only_entry,
    request_stub,
    returns,
)

USER = "usr_" + "a" * 32
CID = "chat_" + "a" * 32
PID = "proj_" + "a" * 32
FID = "file_" + "a" * 32

pytestmark = pytest.mark.asyncio


def _answer(response):
    """(status, first nested error code) of a JSON response."""
    payload = json.loads(response.body)
    error = payload.get("error")
    code = error.get("code") if isinstance(error, dict) else error
    return response.status_code, code


def _sign_in(module, monkeypatch):
    monkeypatch.setattr(module, "auth_ready", lambda request: True)
    monkeypatch.setattr(module, "current_user_id", lambda request: USER)


# --- conversation_routes: 검색·이름변경·휴지통·되살리기·영구삭제 --------------------

def _search_request(store):
    return request_stub(
        query_params={"q": "점검"},
        state=SimpleNamespace(history_store=store))


def _patch_search_limits(monkeypatch):
    monkeypatch.setattr(
        conversation_routes, "verified_pc_tool_limits",
        returns(pc_tool_limits.MEMBER_LIMITS))


async def test_conversation_search_failure_logs(monkeypatch, caplog):
    _sign_in(conversation_routes, monkeypatch)
    _patch_search_limits(monkeypatch)
    log = conversation_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await conversation_routes.api_conversation_search(
            _search_request(SimpleNamespace(search_conversations=broken)))
    assert _answer(response) == (503, "history_unavailable")
    entry = only_entry(
        caplog, log, event="conversation_routes", stage="conversation_search")
    assert entry["at"].endswith(":broken")


async def test_conversation_search_empty_result_is_silent(monkeypatch, caplog):
    _sign_in(conversation_routes, monkeypatch)
    _patch_search_limits(monkeypatch)
    log = conversation_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await conversation_routes.api_conversation_search(
            _search_request(SimpleNamespace(search_conversations=returns([]))))
    assert response.status_code == 200
    assert_silent(caplog, log)


async def test_conversation_update_failure_logs(monkeypatch, caplog):
    _sign_in(conversation_routes, monkeypatch)
    monkeypatch.setattr(
        conversation_routes, "read_bounded_request_body",
        returns(b'{"title": "new"}'))
    store = SimpleNamespace(update_conversation=broken)
    request = request_stub(
        method="PATCH", path_params={"conversation_id": CID},
        state=SimpleNamespace(history_store=store))
    log = conversation_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await conversation_routes.api_conversation_update(request)
    assert _answer(response) == (503, "history_unavailable")
    entry = only_entry(
        caplog, log, event="conversation_routes", stage="conversation_update")
    assert entry["at"].endswith(":broken")


async def test_conversation_update_missing_is_silent(monkeypatch, caplog):
    _sign_in(conversation_routes, monkeypatch)
    monkeypatch.setattr(
        conversation_routes, "read_bounded_request_body",
        returns(b'{"title": "new"}'))
    store = SimpleNamespace(update_conversation=returns(None))
    request = request_stub(
        method="PATCH", path_params={"conversation_id": CID},
        state=SimpleNamespace(history_store=store))
    log = conversation_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await conversation_routes.api_conversation_update(request)
    assert _answer(response) == (404, "not_found")
    assert_silent(caplog, log)


async def test_conversation_trash_failure_logs(monkeypatch, caplog):
    _sign_in(conversation_routes, monkeypatch)
    store = SimpleNamespace(trash_conversation=broken)
    request = request_stub(
        method="DELETE", path_params={"conversation_id": CID},
        state=SimpleNamespace(history_store=store))
    log = conversation_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await conversation_routes.api_conversation_detail(request)
    assert _answer(response) == (503, "history_unavailable")
    entry = only_entry(
        caplog, log, event="conversation_routes", stage="conversation_trash")
    assert entry["at"].endswith(":broken")


async def test_conversation_trash_missing_is_silent(monkeypatch, caplog):
    _sign_in(conversation_routes, monkeypatch)
    store = SimpleNamespace(trash_conversation=returns(False))
    request = request_stub(
        method="DELETE", path_params={"conversation_id": CID},
        state=SimpleNamespace(history_store=store))
    log = conversation_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await conversation_routes.api_conversation_detail(request)
    assert _answer(response) == (404, "not_found")
    assert_silent(caplog, log)


def _restore_request(store):
    return request_stub(
        method="POST", path_params={"conversation_id": CID},
        state=SimpleNamespace(history_store=store))


async def test_conversation_restore_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(
        get_trashed_conversation=broken, restore_conversation=returns(True),
        unmark_conversation_purging=returns(None))
    monkeypatch.setattr(
        conversation_routes, "_conversation_owner_and_id",
        returns((store, USER, CID, None)))
    log = conversation_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await conversation_routes.api_conversation_restore(
            _restore_request(store))
    assert _answer(response) == (503, "history_unavailable")
    entry = only_entry(
        caplog, log, event="conversation_routes", stage="conversation_restore")
    assert entry["at"].endswith(":broken")


async def test_conversation_restore_missing_is_silent(monkeypatch, caplog):
    store = SimpleNamespace(
        get_trashed_conversation=returns(None), restore_conversation=returns(True),
        unmark_conversation_purging=returns(None))
    monkeypatch.setattr(
        conversation_routes, "_conversation_owner_and_id",
        returns((store, USER, CID, None)))
    log = conversation_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await conversation_routes.api_conversation_restore(
            _restore_request(store))
    assert _answer(response) == (404, "not_found")
    assert_silent(caplog, log)


def _permanent_delete_request(store):
    return request_stub(
        method="DELETE", path_params={"conversation_id": CID},
        state=SimpleNamespace(history_store=store))


def _trashed_record():
    return {
        "title": "보관 대화", "purging_at": None,
        "deleted_at": "2026-01-01T00:00:00Z",
    }


async def test_conversation_permanent_delete_mark_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(
        get_trashed_conversation=returns(_trashed_record()),
        mark_conversation_purging=broken,
        purge_conversation=returns(True),
        unmark_conversation_purging=returns(None))
    monkeypatch.setattr(
        conversation_routes, "_conversation_owner_and_id",
        returns((store, USER, CID, None)))
    monkeypatch.setattr(
        conversation_routes, "read_bounded_request_body",
        returns(b'{"title": "\\ubcf4\\uad00 \\ub300\\ud654"}'))
    log = conversation_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await conversation_routes.api_conversation_permanent_delete(
            _permanent_delete_request(store))
    assert _answer(response) == (503, "history_unavailable")
    entry = only_entry(
        caplog, log, event="conversation_routes",
        stage="conversation_permanent_delete_mark")
    assert entry["at"].endswith(":broken")


async def test_conversation_permanent_delete_absent_is_silent(monkeypatch, caplog):
    store = SimpleNamespace(
        get_trashed_conversation=returns(None),
        mark_conversation_purging=returns(True),
        purge_conversation=returns(True),
        unmark_conversation_purging=returns(None))
    monkeypatch.setattr(
        conversation_routes, "_conversation_owner_and_id",
        returns((store, USER, CID, None)))
    log = conversation_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await conversation_routes.api_conversation_permanent_delete(
            _permanent_delete_request(store))
    assert _answer(response) == (404, "not_found")
    assert_silent(caplog, log)


# --- project_file_routes: 프로젝트 확인·파일 목록·업로드·생성 ------------------------

def _identity_request(history):
    return request_stub(
        path_params={"project_id": PID},
        state=SimpleNamespace(project_file_store=object(), history_store=history))


async def test_project_identity_lookup_failure_logs(monkeypatch, caplog):
    _sign_in(project_file_routes, monkeypatch)
    log = project_file_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        uid, pid, error = await project_file_routes._identity(
            _identity_request(SimpleNamespace(get_project=broken)))
    assert uid is None and pid is None
    assert _answer(error) == (503, "project_files_unavailable")
    entry = only_entry(
        caplog, log, event="project_file_routes", stage="project_identity")
    assert entry["at"].endswith(":broken")


async def test_project_identity_missing_is_silent(monkeypatch, caplog):
    _sign_in(project_file_routes, monkeypatch)
    log = project_file_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        uid, pid, error = await project_file_routes._identity(
            _identity_request(SimpleNamespace(get_project=returns(None))))
    assert uid is None and pid is None
    assert _answer(error) == (404, "project_file_not_found")
    assert_silent(caplog, log)


async def test_owner_files_list_failure_logs(monkeypatch, caplog):
    _sign_in(project_file_routes, monkeypatch)
    store = SimpleNamespace(list_owner_files=broken)
    request = request_stub(
        state=SimpleNamespace(project_file_store=store))
    log = project_file_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await project_file_routes.owner_files_collection(request)
    assert _answer(response) == (503, "project_files_unavailable")
    entry = only_entry(
        caplog, log, event="project_file_routes", stage="owner_files_list")
    assert entry["at"].endswith(":broken")


async def test_owner_files_empty_is_silent(monkeypatch, caplog):
    _sign_in(project_file_routes, monkeypatch)
    store = SimpleNamespace(list_owner_files=returns([]))
    request = request_stub(
        state=SimpleNamespace(project_file_store=store))
    log = project_file_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await project_file_routes.owner_files_collection(request)
    assert response.status_code == 200
    assert_silent(caplog, log)


def _collection_request(store, *, method="GET", headers=None, body=b""):
    request = request_stub(
        method=method, headers=headers or {}, body=body,
        state=SimpleNamespace(project_file_store=store))
    request.url = SimpleNamespace(path="/api/projects/" + PID + "/files")
    return request


def _patch_collection_identity(monkeypatch):
    monkeypatch.setattr(
        project_file_routes, "_identity", returns((USER, PID, None)))


async def test_project_files_list_failure_logs(monkeypatch, caplog):
    _patch_collection_identity(monkeypatch)
    store = SimpleNamespace(list_files=broken)
    log = project_file_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await project_file_routes.project_files_collection(
            _collection_request(store))
    assert _answer(response) == (503, "project_files_unavailable")
    entry = only_entry(
        caplog, log, event="project_file_routes", stage="project_files_list")
    assert entry["at"].endswith(":broken")


async def test_project_files_list_empty_is_silent(monkeypatch, caplog):
    _patch_collection_identity(monkeypatch)
    store = SimpleNamespace(list_files=returns([]))
    log = project_file_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await project_file_routes.project_files_collection(
            _collection_request(store))
    assert response.status_code == 200
    assert_silent(caplog, log)


def _patch_spool(monkeypatch):
    @asynccontextmanager
    async def spool(request, *, max_bytes):
        yield io.BytesIO(b"\x89PNG\r\n\x1a\n")

    monkeypatch.setattr(
        project_file_routes, "open_bounded_spooled_request", spool)


async def test_project_file_binary_upload_failure_logs(monkeypatch, caplog):
    _patch_collection_identity(monkeypatch)
    _patch_spool(monkeypatch)
    monkeypatch.setattr(
        project_file_routes, "save_binary_project_file", broken)
    store = SimpleNamespace()
    request = _collection_request(
        store, method="POST",
        headers={
            "content-type": "application/octet-stream",
            "x-padiem-filename": "photo.png",
            "x-padiem-media-type": "image/png",
        })
    log = project_file_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await project_file_routes.project_files_collection(request)
    assert _answer(response) == (503, "project_files_unavailable")
    entry = only_entry(
        caplog, log, event="project_file_routes",
        stage="project_file_binary_upload")
    assert entry["at"].endswith(":broken")


async def test_project_file_create_failure_logs(monkeypatch, caplog):
    _patch_collection_identity(monkeypatch)
    store = SimpleNamespace(create_file=broken)
    request = _collection_request(
        store, method="POST",
        headers={"content-type": "application/json"},
        body=json.dumps({
            "name": "note.txt", "media_type": "text/plain", "text": "hello",
        }).encode())
    log = project_file_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await project_file_routes.project_files_collection(request)
    assert _answer(response) == (503, "project_files_unavailable")
    entry = only_entry(
        caplog, log, event="project_file_routes", stage="project_file_create")
    assert entry["at"].endswith(":broken")
