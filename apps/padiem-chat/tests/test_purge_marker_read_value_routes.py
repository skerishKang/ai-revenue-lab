"""Routes release a "being deleted" marker with the value they read or wrote.

The store only clears a marker whose value matches, so every restore and failed
permanent-delete path must hand the read/written value to the release call.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

import pytest

from app import calendar_routes, conversation_routes, project_file_routes, saved_output_routes
from app.conversation_purge import _PURGING_STALE_AFTER
from _support.purge_marker_evidence import Unmark
from _support.swallowed_failure_evidence import (
    USER,
    broken,
    request_stub,
    returns,
    returns_value,
)

TITLE = "Synthetic title"


def _stale_dt():
    return datetime.now(timezone.utc) - _PURGING_STALE_AFTER * 2


def _new_dt():
    return datetime.now(timezone.utc) + timedelta(minutes=5)


CALENDAR = {
    "appointment": SimpleNamespace(
        restore_route=calendar_routes.calendar_appointment_restore,
        delete_route=calendar_routes.calendar_appointment_permanent_delete,
        get="get_trashed_appointment", restore="restore_appointment",
        mark="mark_appointment_purging", unmark="unmark_appointment_purging",
        purge="purge_appointment", param="appointment_id",
        conflict="appointment_purge_in_progress", missing="appointment_not_found",
    ),
    "work_log": SimpleNamespace(
        restore_route=calendar_routes.calendar_work_log_restore,
        delete_route=calendar_routes.calendar_work_log_permanent_delete,
        get="get_trashed_work_log", restore="restore_work_log",
        mark="mark_work_log_purging", unmark="unmark_work_log_purging",
        purge="purge_work_log", param="log_id",
        conflict="work_log_purge_in_progress", missing="work_log_not_found",
    ),
}

KINDS = sorted(CALENDAR)


def _calendar(monkeypatch, kind, route, store, *, body=None):
    spec = CALENDAR[kind]
    monkeypatch.setattr(calendar_routes, "_require_owner", returns_value(USER))
    monkeypatch.setattr(calendar_routes, "_get_calendar_store", returns_value(store))
    monkeypatch.setattr(calendar_routes, "_resolve_memory_workspace", returns("ws_synthetic"))
    monkeypatch.setattr(calendar_routes, "_read_json_body", returns(body or {"name": TITLE}))
    request = request_stub(method="POST", path_params={spec.param: "id_synthetic"})
    return asyncio.run(route(request))


@pytest.mark.parametrize("kind", KINDS)
def test_calendar_restore_releases_with_the_read_marker(monkeypatch, kind):
    spec = CALENDAR[kind]
    marker = _stale_dt()
    record = SimpleNamespace(title=TITLE, deleted_at=datetime.now(timezone.utc), purging_at=marker)
    unmark = Unmark()
    store = SimpleNamespace(**{
        spec.get: returns(record), spec.restore: returns(False),
        spec.unmark: unmark})
    _calendar(monkeypatch, kind, spec.restore_route, store)
    assert [call[1]["purging_at"] for call in unmark.calls] == [marker]


@pytest.mark.parametrize("kind", KINDS)
def test_calendar_delete_failure_releases_with_the_marker_it_wrote(monkeypatch, kind):
    spec = CALENDAR[kind]
    marker = _new_dt()
    state = {"marked": False}

    async def get_trashed(*args, **kwargs):
        return SimpleNamespace(
            title=TITLE, deleted_at=datetime.now(timezone.utc),
            purging_at=marker if state["marked"] else None)

    async def mark(*args, **kwargs):
        state["marked"] = True
        return True

    unmark = Unmark()
    store = SimpleNamespace(**{
        spec.get: get_trashed, spec.mark: mark, spec.unmark: unmark,
        spec.purge: returns(False)})
    _calendar(monkeypatch, kind, spec.delete_route, store)
    assert [call[1]["purging_at"] for call in unmark.calls] == [marker]


def test_conversation_releases_with_the_read_and_written_marker(monkeypatch):
    stale = (_stale_dt()).isoformat().replace("+00:00", "Z")
    record = {"title": TITLE, "deleted_at": datetime.now(timezone.utc).isoformat(),
              "purging_at": stale}
    restore_unmark = Unmark()
    store = SimpleNamespace(
        get_trashed_conversation=returns(record), restore_conversation=returns(False),
        unmark_conversation_purging=restore_unmark)
    monkeypatch.setattr(
        conversation_routes, "_conversation_owner_and_id",
        returns((store, USER, "cnv_synthetic", None)))
    asyncio.run(conversation_routes.api_conversation_restore(
        request_stub(method="POST")))
    assert [call[1]["purging_at"] for call in restore_unmark.calls] == [stale]

    delete_unmark = Unmark()
    store = SimpleNamespace(
        get_trashed_conversation=returns({**record, "purging_at": None}),
        mark_conversation_purging=returns("marked-new"),
        purge_conversation=returns(False),
        unmark_conversation_purging=delete_unmark)
    monkeypatch.setattr(
        conversation_routes, "_conversation_owner_and_id",
        returns((store, USER, "cnv_synthetic", None)))
    monkeypatch.setattr(
        conversation_routes, "read_bounded_request_body",
        returns(json.dumps({"title": TITLE}).encode()))
    asyncio.run(conversation_routes.api_conversation_permanent_delete(
        request_stub(method="POST")))
    assert [call[1]["purging_at"] for call in delete_unmark.calls] == ["marked-new"]


def test_saved_output_releases_with_the_read_and_written_marker(monkeypatch):
    stale = _stale_dt().isoformat().replace("+00:00", "Z")
    monkeypatch.setattr(saved_output_routes, "auth_ready", returns_value(True))
    monkeypatch.setattr(saved_output_routes, "current_user_id", returns_value(USER))
    monkeypatch.setattr(saved_output_routes, "validate_output_id", lambda value: value)
    monkeypatch.setattr(saved_output_routes, "project_file_trash_expired", returns_value(False))

    record = SimpleNamespace(title=TITLE, deleted_at=datetime.now(timezone.utc).isoformat(),
                             purging_at=stale)
    restore_unmark = Unmark()
    restore_store = SimpleNamespace(
        restore_output=returns(False), unmark_output_purging=restore_unmark)
    monkeypatch.setattr(
        saved_output_routes, "_trashed_output", returns((restore_store, record)))
    asyncio.run(saved_output_routes.output_restore(
        request_stub(method="POST", path_params={"output_id": "out_synthetic"})))
    assert [call[1]["purging_at"] for call in restore_unmark.calls] == [stale]

    marker = _new_dt().isoformat().replace("+00:00", "Z")
    state = {"marked": False}

    async def trashed_output(request, uid, output_id):
        current = SimpleNamespace(
            title=TITLE, deleted_at=datetime.now(timezone.utc).isoformat(),
            purging_at=marker if state["marked"] else None)
        return store, current

    async def mark(uid, output_id):
        state["marked"] = True
        return True

    delete_unmark = Unmark()
    store = SimpleNamespace(mark_output_purging=mark, purge_output=returns(False),
                            unmark_output_purging=delete_unmark)
    monkeypatch.setattr(saved_output_routes, "_trashed_output", trashed_output)
    monkeypatch.setattr(saved_output_routes, "_json_body", returns({"name": TITLE}))
    asyncio.run(saved_output_routes.output_permanent_delete(
        request_stub(method="POST", path_params={"output_id": "out_synthetic"})))
    assert [call[1]["purging_at"] for call in delete_unmark.calls] == [marker]


def test_project_file_releases_with_the_read_and_written_marker(monkeypatch):
    stale = _stale_dt().isoformat().replace("+00:00", "Z")
    monkeypatch.setattr(
        project_file_routes, "_identity", returns((USER, "prj_synthetic", None)))
    monkeypatch.setattr(project_file_routes, "validate_file_id", lambda value: value)
    monkeypatch.setattr(project_file_routes, "project_file_trash_expired", returns_value(False))

    record = SimpleNamespace(deleted_at=datetime.now(timezone.utc).isoformat(),
                             purging_at=stale, media_type="text/plain")
    restore_unmark = Unmark()
    restore_store = SimpleNamespace(restore_file=returns(False),
                                    unmark_file_purging=restore_unmark)
    monkeypatch.setattr(
        project_file_routes, "_trashed_record", returns(record))
    state = SimpleNamespace(
        project_file_store=restore_store,
        workspace_document_store=SimpleNamespace(r2_bucket=object()))
    asyncio.run(project_file_routes.project_file_restore(
        request_stub(method="POST", path_params={"file_id": "fil_synthetic"}, state=state)))
    assert [call[1]["purging_at"] for call in restore_unmark.calls] == [stale]

    marker = _new_dt().isoformat().replace("+00:00", "Z")
    marks = {"marked": False}

    async def trashed_record(store, uid, pid, fid):
        return SimpleNamespace(
            deleted_at=datetime.now(timezone.utc).isoformat(),
            purging_at=marker if marks["marked"] else None,
            media_type="extracted/pdf")

    async def mark(uid, pid, fid):
        marks["marked"] = True
        return True

    delete_unmark = Unmark()
    delete_store = SimpleNamespace(mark_file_purging=mark, unmark_file_purging=delete_unmark)
    monkeypatch.setattr(project_file_routes, "_trashed_record", trashed_record)
    monkeypatch.setattr(project_file_routes, "_original_exists", returns(True))
    monkeypatch.setattr(project_file_routes, "_r2_call", broken)
    monkeypatch.setattr(project_file_routes, "original_object_missing", returns_value(False))
    monkeypatch.setattr(
        project_file_routes, "_project_original_object_key", returns_value("object-key"))
    state = SimpleNamespace(
        project_file_store=delete_store,
        workspace_document_store=SimpleNamespace(r2_bucket=object()))
    asyncio.run(project_file_routes.project_file_permanent_delete(
        request_stub(method="POST", path_params={"file_id": "fil_synthetic"}, state=state)))
    assert [call[1]["purging_at"] for call in delete_unmark.calls] == [marker]
