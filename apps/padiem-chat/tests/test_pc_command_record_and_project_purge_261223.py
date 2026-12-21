"""Failure paths keep the user answer and do not strand a run or a purge marker.

- A PC command whose run row could not be recorded is never dispatched; the
  answer says it did not run instead of leaving a result that cannot return.
- A project permanent delete whose purge claim could not be written away keeps
  its own answer; the stale claim is released by the next restore or delete.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app import chat_pc_command as lane
from app import project_routes as projects
from app import purge_marker
from app.conversation_purge import _PURGING_STALE_AFTER
from app import oracle_mesh_read_return_routes as mesh
from _support.swallowed_failure_evidence import (
    BODY, USER, broken, only_entry, request_stub, returns,
)

PROJECT = "proj_" + "a" * 32
CONTEXT = {"workspace_id": "ws-1", "pc_tools": {"device_id": "pc_device_1"}}
NOW = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
STALE = (datetime.now(timezone.utc) - _PURGING_STALE_AFTER * 2).isoformat().replace("+00:00", "Z")

pytestmark = pytest.mark.asyncio


def _pc_request():
    return request_stub(state=SimpleNamespace(settings=SimpleNamespace(auth_mode="off")))


async def _dispatch(store):
    return await lane.dispatch_chat_pc_command(
        _pc_request(), uid=USER, raw={}, user_text="run it", command="whoami",
        pc_context=CONTEXT, conversation_id=None, store=store,
    )


async def test_pc_command_record_failure_refuses_dispatch_and_logs(monkeypatch, caplog):
    calls = []

    async def dispatch(request, **kwargs):
        calls.append(kwargs)
        return SimpleNamespace(status_code=200)

    monkeypatch.setattr(mesh, "dispatch_oracle_mesh_command_intent", dispatch)
    store = SimpleNamespace(begin_chat_stream_turn=returns("chat_1"), record_claw_run=broken)
    with caplog.at_level(logging.WARNING, logger=lane._LOG.name):
        response = await _dispatch(store)
    assert response.status_code == 503
    payload = json.loads(response.body)
    assert payload["error"]["code"] == "chat_pc_store_unavailable"
    assert "실행하지 않았습니다" in payload["error"]["message"]
    assert calls == []
    entry = only_entry(
        caplog, lane._LOG.name, event="chat_pc_command", stage="dispatch_record_run")
    assert entry["at"].endswith(":broken")


async def test_pc_command_record_success_dispatches_as_before(monkeypatch, caplog):
    calls = []

    async def dispatch(request, **kwargs):
        calls.append(kwargs)
        return SimpleNamespace(status_code=200)

    recorded = []

    async def record_run(**kwargs):
        recorded.append(kwargs)

    monkeypatch.setattr(mesh, "dispatch_oracle_mesh_command_intent", dispatch)
    store = SimpleNamespace(
        begin_chat_stream_turn=returns("chat_1"), record_claw_run=record_run)
    with caplog.at_level(logging.WARNING, logger=lane._LOG.name):
        response = await _dispatch(store)
    assert response.status_code == 200
    payload = json.loads(response.body)
    assert payload["decision_status"] == "pc_command_pending"
    assert payload["conversation_id"] == "chat_1"
    assert recorded[0]["run_id"] == payload["pc_run_id"]
    assert len(calls) == 1
    assert [record for record in caplog.records if record.name == lane._LOG.name] == []


def _project_request(store, *, method="DELETE", body=None, extra_state=None):
    state = {"history_store": store}
    state.update(extra_state or {})
    raw = json.dumps(body).encode("utf-8") if body is not None else b""
    return request_stub(
        method=method, path_params={"project_id": PROJECT},
        state=SimpleNamespace(**state), body=raw,
    )


def _owner(monkeypatch):
    monkeypatch.setattr(projects, "auth_ready", lambda request: True)
    monkeypatch.setattr(projects, "current_user_id", lambda request: USER)


async def test_project_restore_releases_stale_purging_marker(monkeypatch):
    _owner(monkeypatch)
    calls = []

    async def unmark(user_id, project_id, *, purging_at=None):
        calls.append((user_id, project_id, purging_at))
        return True

    record = SimpleNamespace(
        id=PROJECT, name="P", instructions="", deleted_at=NOW, purging_at=STALE)
    restored = SimpleNamespace(public_dict=lambda: {"id": PROJECT})
    store = SimpleNamespace(
        get_trashed_project=returns(record), restore_project=returns(True),
        unmark_project_purging=unmark, get_project=returns(restored),
    )
    response = await projects.project_restore(_project_request(store, method="POST"))
    assert response.status_code == 200
    assert json.loads(response.body)["restored"] is True
    assert calls == [(USER, PROJECT, STALE)]


async def test_project_restore_keeps_a_fresh_purging_marker(monkeypatch):
    _owner(monkeypatch)
    calls = []

    async def unmark(user_id, project_id, *, purging_at=None):
        calls.append((user_id, project_id, purging_at))
        return True

    record = SimpleNamespace(
        id=PROJECT, name="P", instructions="", deleted_at=NOW, purging_at=NOW)
    store = SimpleNamespace(
        get_trashed_project=returns(record), restore_project=returns(True),
        unmark_project_purging=unmark,
    )
    response = await projects.project_restore(_project_request(store, method="POST"))
    assert response.status_code == 409
    assert json.loads(response.body)["error"]["code"] == "project_purge_in_progress"
    assert calls == []


async def test_failed_original_delete_logs_failed_unmark_and_keeps_marker(
        monkeypatch, caplog):
    _owner(monkeypatch)
    state = {"purging_at": None}

    async def get_trashed(user_id, project_id):
        return SimpleNamespace(
            id=PROJECT, name="P", instructions="", deleted_at=NOW,
            purging_at=state["purging_at"])

    async def mark(user_id, project_id):
        state["purging_at"] = NOW
        return True

    async def unmark(user_id, project_id, *, purging_at=None):
        raise RuntimeError(BODY)

    async def delete(key):
        raise RuntimeError("storage down")

    async def trash_file(*args, **kwargs):
        return True

    async def purge_file(*args, **kwargs):
        return True

    file_store = SimpleNamespace(
        list_files=returns([SimpleNamespace(
            id="fil_" + "1" * 32, media_type="extracted/pdf", deleted_at=None)]),
        trash_file=trash_file, purge_file=purge_file,
    )
    store = SimpleNamespace(
        get_trashed_project=get_trashed, mark_project_purging=mark,
        unmark_project_purging=unmark, purge_project=returns(True),
    )
    extra = {
        "project_file_store": file_store,
        "workspace_document_store": SimpleNamespace(r2_bucket=SimpleNamespace(delete=delete)),
    }
    request = _project_request(store, body={"name": "P"}, extra_state=extra)
    with caplog.at_level(logging.WARNING, logger=purge_marker._LOG.name):
        response = await projects.project_permanent_delete(request)
    assert response.status_code == 502
    payload = json.loads(response.body)
    assert payload["error"]["code"] == "project_original_delete_failed"
    assert payload["error"]["retryable"] is True
    assert state["purging_at"] == NOW
    entry = only_entry(
        caplog, purge_marker._LOG.name, event="project_routes",
        stage="project_purge_unmark")
    assert entry["at"].endswith(":unmark")


async def test_failed_purge_answers_not_found_even_when_unmark_fails(monkeypatch, caplog):
    _owner(monkeypatch)
    calls = []

    async def unmark(user_id, project_id, *, purging_at=None):
        calls.append(purging_at)
        raise RuntimeError(BODY)

    record = SimpleNamespace(
        id=PROJECT, name="P", instructions="", deleted_at=NOW, purging_at=None)
    store = SimpleNamespace(
        get_trashed_project=returns(record), mark_project_purging=returns(True),
        purge_project=returns(False), unmark_project_purging=unmark,
    )
    request = _project_request(store, body={"name": "P"})
    with caplog.at_level(logging.WARNING, logger=purge_marker._LOG.name):
        response = await projects.project_permanent_delete(request)
    assert response.status_code == 404
    assert json.loads(response.body)["error"]["code"] == "project_not_found"
    assert calls == [None]
    only_entry(
        caplog, purge_marker._LOG.name, event="project_routes",
        stage="project_purge_unmark")


async def test_next_restore_releases_marker_left_by_failed_unmark(monkeypatch):
    _owner(monkeypatch)
    state = {"purging_at": STALE}
    calls = []

    async def get_trashed(user_id, project_id):
        return SimpleNamespace(
            id=PROJECT, name="P", instructions="", deleted_at=NOW,
            purging_at=state["purging_at"])

    async def unmark(user_id, project_id, *, purging_at=None):
        calls.append(purging_at)
        state["purging_at"] = None
        return True

    restored = SimpleNamespace(public_dict=lambda: {"id": PROJECT})
    store = SimpleNamespace(
        get_trashed_project=get_trashed, restore_project=returns(True),
        unmark_project_purging=unmark, get_project=returns(restored),
    )
    response = await projects.project_restore(_project_request(store, method="POST"))
    assert response.status_code == 200
    assert state["purging_at"] is None
    assert calls == [STALE]
