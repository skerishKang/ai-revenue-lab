"""#10034 chat batch 21: 사용자 흐름에 가까운 열 곳의 삼킨 실패가 종류와 자리를 남긴다.

열 곳 모두 응답·반환값은 그대로다. 실패 경로는 예외 종류와 자리를 한 줄 남기고
(메시지는 남기지 않는다), 정상 경로는 한 줄도 남기지 않는다.
"""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

from app import claw_memory_routes
from _support.swallowed_failure_evidence import (
    assert_silent,
    broken,
    only_entry,
    request_stub,
    returns,
)

USER = "usr_" + "a" * 32
WORKSPACE = "ws_synthetic"
MEMORY_ID = "mem_" + "a" * 32

pytestmark = pytest.mark.asyncio


def _answer(response):
    """(status, first nested error code) of a JSON response."""
    payload = json.loads(response.body)
    error = payload.get("error")
    code = error.get("code") if isinstance(error, dict) else error
    return response.status_code, code


def _patch_owner(monkeypatch):
    monkeypatch.setattr(claw_memory_routes, "_require_owner", lambda request: USER)
    monkeypatch.setattr(
        claw_memory_routes, "_resolve_memory_workspace", returns(WORKSPACE))


def _request(*, method="GET", query=None, path_params=None, body=b""):
    return request_stub(
        method=method, query_params=query or {}, path_params=path_params or {},
        headers={"content-type": "application/json"}, body=body,
        state=SimpleNamespace(approved_memory_store=None))


def _store(**kwargs):
    return SimpleNamespace(**kwargs)


# --- _resolve_memory_workspace: 공용 로그인 사용자의 작업 공간 확인 -----------------

async def test_resolve_memory_workspace_shared_failure_logs(monkeypatch, caplog):
    from app.control_plane_identity import IdentityBridgeError

    async def not_linked(*args, **kwargs):
        raise IdentityBridgeError(409, "control_plane_identity_not_linked", "not linked")

    async def broken_owner(*args, **kwargs):
        raise RuntimeError("synthetic-private-failure-marker")

    monkeypatch.setattr(claw_memory_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(
        claw_memory_routes, "resolve_refreshed_session", not_linked)
    monkeypatch.setattr(
        claw_memory_routes, "request_canonical_session_id", lambda request: None)
    request = request_stub(state=SimpleNamespace(
        identity_shadow_store=object(),
        control_plane_identity_authority=object()))
    request.state.padiem_shared_user_id = USER
    import app.chat_pc_drive as chat_pc_drive
    monkeypatch.setattr(chat_pc_drive, "_resolve_chat_owner", broken_owner)
    log = claw_memory_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        result = await claw_memory_routes._resolve_memory_workspace(request, USER)
    assert result is None
    entry = only_entry(
        caplog, log, event="claw_memory_routes",
        stage="resolve_memory_workspace_shared")
    assert entry["at"].endswith(":broken_owner")


# --- claw_memory_approve / list / detail / update / delete -------------------------

async def test_memory_approve_failure_logs(monkeypatch, caplog):
    _patch_owner(monkeypatch)
    monkeypatch.setattr(
        claw_memory_routes, "_read_json_body",
        returns({"approved": True, "proposal": {"name": "n", "note": "x"}}))
    monkeypatch.setattr(
        claw_memory_routes, "canonicalize_proposal", lambda data: {"name": "n"})
    store = _store(approve_memory=broken)
    monkeypatch.setattr(
        claw_memory_routes, "_approved_store", lambda request: store)
    log = claw_memory_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await claw_memory_routes.claw_memory_approve(_request())
    assert _answer(response) == (503, "approved_memory_write_failed")
    entry = only_entry(
        caplog, log, event="claw_memory_routes", stage="memory_approve")
    assert entry["at"].endswith(":broken")


async def test_memory_list_trashed_failure_logs(monkeypatch, caplog):
    _patch_owner(monkeypatch)
    store = _store(
        list_approved_memories=returns([]),
        list_trashed_approved_memories_page=broken)
    monkeypatch.setattr(
        claw_memory_routes, "_approved_store", lambda request: store)
    log = claw_memory_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await claw_memory_routes.claw_memory_list(
            _request(query={"trashed": "1"}))
    assert _answer(response) == (503, "approved_memory_read_failed")
    entry = only_entry(
        caplog, log, event="claw_memory_routes", stage="memory_list_trashed")
    assert entry["at"].endswith(":broken")


async def test_memory_list_failure_logs(monkeypatch, caplog):
    _patch_owner(monkeypatch)
    store = _store(list_approved_memories=broken)
    monkeypatch.setattr(
        claw_memory_routes, "_approved_store", lambda request: store)
    log = claw_memory_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await claw_memory_routes.claw_memory_list(_request())
    assert _answer(response) == (503, "approved_memory_read_failed")
    entry = only_entry(
        caplog, log, event="claw_memory_routes", stage="memory_list")
    assert entry["at"].endswith(":broken")


async def test_memory_list_empty_is_silent(monkeypatch, caplog):
    _patch_owner(monkeypatch)
    store = _store(list_approved_memories=returns([]))
    monkeypatch.setattr(
        claw_memory_routes, "_approved_store", lambda request: store)
    log = claw_memory_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await claw_memory_routes.claw_memory_list(_request())
    assert response.status_code == 200
    assert_silent(caplog, log)


async def test_memory_detail_failure_logs(monkeypatch, caplog):
    _patch_owner(monkeypatch)
    store = _store(get_approved_memory=broken)
    monkeypatch.setattr(
        claw_memory_routes, "_approved_store", lambda request: store)
    log = claw_memory_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await claw_memory_routes.claw_memory_detail(
            _request(path_params={"memory_id": MEMORY_ID}))
    assert _answer(response) == (503, "approved_memory_read_failed")
    entry = only_entry(
        caplog, log, event="claw_memory_routes", stage="memory_detail")
    assert entry["at"].endswith(":broken")


async def test_memory_detail_missing_is_silent(monkeypatch, caplog):
    _patch_owner(monkeypatch)
    store = _store(get_approved_memory=returns(None))
    monkeypatch.setattr(
        claw_memory_routes, "_approved_store", lambda request: store)
    log = claw_memory_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await claw_memory_routes.claw_memory_detail(
            _request(path_params={"memory_id": MEMORY_ID}))
    assert _answer(response) == (404, "approved_memory_not_found")
    assert_silent(caplog, log)


async def test_memory_update_failure_logs(monkeypatch, caplog):
    _patch_owner(monkeypatch)
    monkeypatch.setattr(
        claw_memory_routes, "_read_json_body",
        returns({"name": "new", "note": "n"}))
    monkeypatch.setattr(
        claw_memory_routes, "canonicalize_edit", lambda data: {"name": "new"})
    store = _store(update_approved_memory=broken)
    monkeypatch.setattr(
        claw_memory_routes, "_approved_store", lambda request: store)
    log = claw_memory_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await claw_memory_routes.claw_memory_update(
            _request(method="PATCH", path_params={"memory_id": MEMORY_ID}))
    assert _answer(response) == (503, "approved_memory_write_failed")
    entry = only_entry(
        caplog, log, event="claw_memory_routes", stage="memory_update")
    assert entry["at"].endswith(":broken")


async def test_memory_delete_failure_logs(monkeypatch, caplog):
    _patch_owner(monkeypatch)
    store = _store(trash_approved_memory=broken)
    monkeypatch.setattr(
        claw_memory_routes, "_approved_store", lambda request: store)
    log = claw_memory_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await claw_memory_routes.claw_memory_delete(
            _request(method="DELETE", path_params={"memory_id": MEMORY_ID}))
    assert _answer(response) == (503, "approved_memory_write_failed")
    entry = only_entry(
        caplog, log, event="claw_memory_routes", stage="memory_delete")
    assert entry["at"].endswith(":broken")


# --- _trashed_memory_record / claw_memory_restore / permanent_delete ---------------

async def test_trashed_memory_record_failure_logs(monkeypatch, caplog):
    _patch_owner(monkeypatch)
    store = _store(get_trashed_approved_memory=broken)
    monkeypatch.setattr(
        claw_memory_routes, "_approved_store", lambda request: store)
    log = claw_memory_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        result = await claw_memory_routes._trashed_memory_record(
            _request(), USER, MEMORY_ID)
    assert result[0] is None and result[1] is None and result[2] is None
    assert _answer(result[3]) == (503, "approved_memory_read_failed")
    entry = only_entry(
        caplog, log, event="claw_memory_routes", stage="trashed_memory_record")
    assert entry["at"].endswith(":broken")


async def test_memory_restore_failure_logs(monkeypatch, caplog):
    _patch_owner(monkeypatch)
    record = {"purging_at": None, "deleted_at": "2026-12-19T00:00:00Z"}
    monkeypatch.setattr(
        claw_memory_routes, "_trashed_memory_record",
        returns((_store(restore_approved_memory=broken, get_approved_memory=returns(None)),
                 WORKSPACE, record, None)))
    log = claw_memory_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await claw_memory_routes.claw_memory_restore(
            _request(method="POST", path_params={"memory_id": MEMORY_ID}))
    assert _answer(response) == (503, "approved_memory_write_failed")
    entry = only_entry(
        caplog, log, event="claw_memory_routes", stage="memory_restore")
    assert entry["at"].endswith(":broken")


async def test_memory_permanent_delete_failure_logs(monkeypatch, caplog):
    _patch_owner(monkeypatch)
    record = {"purging_at": None, "name": "기억"}
    store = _store(
        mark_approved_memory_purging=returns(True),
        unmark_approved_memory_purging=returns(True),
        purge_approved_memory=broken)
    monkeypatch.setattr(
        claw_memory_routes, "_trashed_memory_record",
        returns((store, WORKSPACE, record, None)))
    monkeypatch.setattr(
        claw_memory_routes, "_read_json_body",
        returns({"name": "기억"}))
    log = claw_memory_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await claw_memory_routes.claw_memory_permanent_delete(
            _request(method="DELETE", path_params={"memory_id": MEMORY_ID}))
    assert _answer(response) == (503, "approved_memory_write_failed")
    entry = only_entry(
        caplog, log, event="claw_memory_routes",
        stage="memory_permanent_delete")
    assert entry["at"].endswith(":broken")


async def test_memory_permanent_delete_missing_is_silent(monkeypatch, caplog):
    _patch_owner(monkeypatch)
    store = _store(get_trashed_approved_memory=returns(None))
    monkeypatch.setattr(
        claw_memory_routes, "_approved_store", lambda request: store)
    log = claw_memory_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await claw_memory_routes.claw_memory_permanent_delete(
            _request(method="DELETE", path_params={"memory_id": MEMORY_ID}))
    assert _answer(response) == (404, "approved_memory_not_found")
    assert_silent(caplog, log)
