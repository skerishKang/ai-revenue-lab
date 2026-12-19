"""#10034 12th batch (2/2): a "being deleted" marker nobody owns no longer blocks forever.

Restore and permanent delete release a marker older than the retention purge's reclaim
window and go on; a fresh marker keeps its old "being deleted" answer; a failed release
of the marker a request wrote itself is logged. Conversation, saved output, project file.
"""
from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

import pytest

from app import conversation_routes
from app import project_file_routes
from app import purge_marker
from app import saved_output_routes
from _support.purge_marker_evidence import (
    Unmark,
    answer,
    fresh_marker,
    iso,
    moment,
    stale_marker,
)
from _support.swallowed_failure_evidence import (
    BODY,
    USER,
    assert_silent,
    broken,
    only_entry,
    request_stub,
    returns,
    returns_value,
)

LOG = purge_marker._LOG.name


# --- conversation ---------------------------------------------------------------------

def _conversation(monkeypatch, route, *, marker, unmark, mark=None, purge=None,
                  title="Synthetic conversation"):
    record = {"title": "Synthetic conversation", "deleted_at": iso(moment()),
              "purging_at": marker}
    restore = Unmark(result=False)
    store = SimpleNamespace(
        get_trashed_conversation=returns(record), restore_conversation=restore,
        mark_conversation_purging=mark or returns("marked-at"),
        purge_conversation=purge or returns(True), unmark_conversation_purging=unmark)
    monkeypatch.setattr(
        conversation_routes, "_conversation_owner_and_id",
        returns((store, USER, "cnv_synthetic", None)))
    monkeypatch.setattr(
        conversation_routes, "read_bounded_request_body",
        returns(json.dumps({"title": title}).encode()))
    return asyncio.run(route(request_stub(method="POST"))), restore


def test_conversation_restore_releases_a_stale_marker_and_goes_on(monkeypatch):
    unmark = Unmark()
    response, restore = _conversation(
        monkeypatch, conversation_routes.api_conversation_restore,
        marker=stale_marker(), unmark=unmark)
    assert len(unmark.calls) == 1 and len(restore.calls) == 1
    assert answer(response) == (404, "not_found")


def test_conversation_restore_keeps_a_fresh_marker(monkeypatch):
    unmark = Unmark()
    response, restore = _conversation(
        monkeypatch, conversation_routes.api_conversation_restore,
        marker=fresh_marker(), unmark=unmark)
    assert unmark.calls == [] and restore.calls == []
    assert answer(response) == (409, "conversation_purge_in_progress")


def test_conversation_delete_releases_a_stale_marker_and_goes_on(monkeypatch):
    unmark = Unmark()
    response, _ = _conversation(
        monkeypatch, conversation_routes.api_conversation_permanent_delete,
        marker=stale_marker(), unmark=unmark)
    assert len(unmark.calls) == 1
    assert response.status_code == 200


def test_conversation_delete_keeps_a_fresh_marker(monkeypatch):
    unmark = Unmark()
    response, _ = _conversation(
        monkeypatch, conversation_routes.api_conversation_permanent_delete,
        marker=fresh_marker(), unmark=unmark)
    assert unmark.calls == []
    assert answer(response) == (409, "conversation_purge_in_progress")


def test_conversation_delete_unmark_failure_after_failed_purge_logs(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=LOG):
        response, _ = _conversation(
            monkeypatch, conversation_routes.api_conversation_permanent_delete,
            marker=None, unmark=Unmark(error=RuntimeError(BODY)), purge=returns(False))
    assert answer(response) == (503, "conversation_trash_unavailable")
    entry = only_entry(
        caplog, LOG, event="conversation_routes",
        stage="conversation_permanent_delete_unmark_not_purged")
    assert entry["at"].endswith(":__call__")


def test_conversation_delete_unmark_success_after_failed_purge_is_silent(monkeypatch, caplog):
    unmark = Unmark()
    with caplog.at_level(logging.WARNING, logger=LOG):
        response, _ = _conversation(
            monkeypatch, conversation_routes.api_conversation_permanent_delete,
            marker=None, unmark=unmark, purge=returns(False))
    assert answer(response) == (503, "conversation_trash_unavailable")
    assert len(unmark.calls) == 1
    assert_silent(caplog, LOG)


# --- saved output ---------------------------------------------------------------------

def _output(monkeypatch, route, *, marker, unmark, mark=None, purge=None,
            name="Synthetic output"):
    record = SimpleNamespace(
        title="Synthetic output", deleted_at=iso(moment()), purging_at=marker)
    restore = Unmark(result=False)
    store = SimpleNamespace(
        restore_output=restore, mark_output_purging=mark or returns(True),
        unmark_output_purging=unmark, purge_output=purge or returns(True),
        get_output=returns(None))
    monkeypatch.setattr(saved_output_routes, "auth_ready", returns_value(True))
    monkeypatch.setattr(saved_output_routes, "current_user_id", returns_value(USER))
    monkeypatch.setattr(saved_output_routes, "validate_output_id", lambda value: value)
    monkeypatch.setattr(saved_output_routes, "_trashed_output", returns((store, record)))
    monkeypatch.setattr(saved_output_routes, "project_file_trash_expired", returns_value(False))
    monkeypatch.setattr(saved_output_routes, "_json_body", returns({"name": name}))
    request = request_stub(method="POST", path_params={"output_id": "out_synthetic"})
    return asyncio.run(route(request)), restore


def test_output_restore_releases_a_stale_marker_and_goes_on(monkeypatch):
    unmark = Unmark()
    response, restore = _output(
        monkeypatch, saved_output_routes.output_restore, marker=stale_marker(), unmark=unmark)
    assert len(unmark.calls) == 1 and len(restore.calls) == 1
    assert answer(response) == (404, "saved_output_not_found")


def test_output_restore_keeps_a_fresh_marker(monkeypatch):
    unmark = Unmark()
    response, restore = _output(
        monkeypatch, saved_output_routes.output_restore, marker=fresh_marker(), unmark=unmark)
    assert unmark.calls == [] and restore.calls == []
    assert answer(response) == (409, "saved_output_purge_in_progress")


def test_output_delete_releases_a_stale_marker_and_goes_on(monkeypatch):
    unmark = Unmark()
    response, _ = _output(
        monkeypatch, saved_output_routes.output_permanent_delete,
        marker=stale_marker(), unmark=unmark)
    assert len(unmark.calls) == 1
    assert response.status_code == 200


def test_output_delete_keeps_a_fresh_marker(monkeypatch):
    unmark = Unmark()
    response, _ = _output(
        monkeypatch, saved_output_routes.output_permanent_delete,
        marker=fresh_marker(), unmark=unmark)
    assert unmark.calls == []
    assert answer(response) == (409, "saved_output_purge_in_progress")


def test_output_delete_unmark_failure_after_failed_purge_logs(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=LOG):
        error_response, _ = _output(
            monkeypatch, saved_output_routes.output_permanent_delete, marker=None,
            unmark=Unmark(error=RuntimeError(BODY)), purge=Unmark(error=RuntimeError(BODY)))
    assert answer(error_response) == (503, "saved_outputs_unavailable")
    only_entry(caplog, LOG, event="saved_output_routes",
               stage="output_permanent_delete_unmark_after_error")
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=LOG):
        missing_response, _ = _output(
            monkeypatch, saved_output_routes.output_permanent_delete, marker=None,
            unmark=Unmark(error=RuntimeError(BODY)), purge=returns(False))
    assert answer(missing_response) == (404, "saved_output_not_found")
    only_entry(caplog, LOG, event="saved_output_routes",
               stage="output_permanent_delete_unmark_not_purged")


def test_output_delete_unmark_success_after_failed_purge_is_silent(monkeypatch, caplog):
    unmark = Unmark()
    with caplog.at_level(logging.WARNING, logger=LOG):
        response, _ = _output(
            monkeypatch, saved_output_routes.output_permanent_delete, marker=None,
            unmark=unmark, purge=returns(False))
    assert answer(response) == (404, "saved_output_not_found")
    assert len(unmark.calls) == 1
    assert_silent(caplog, LOG)


# --- project file ---------------------------------------------------------------------

def _project(monkeypatch, route, *, marker, unmark, media_type="text/plain", mark=None,
             purge=None):
    record = SimpleNamespace(
        deleted_at=iso(moment()), purging_at=marker, media_type=media_type)
    restore = Unmark(result=False)
    store = SimpleNamespace(
        restore_file=restore, unmark_file_purging=unmark, get_file=returns(None),
        mark_file_purging=mark or returns(True), purge_file=purge or returns(True))
    monkeypatch.setattr(
        project_file_routes, "_identity", returns((USER, "prj_synthetic", None)))
    monkeypatch.setattr(project_file_routes, "validate_file_id", lambda value: value)
    monkeypatch.setattr(project_file_routes, "_trashed_record", returns(record))
    monkeypatch.setattr(project_file_routes, "project_file_trash_expired", returns_value(False))
    state = SimpleNamespace(
        project_file_store=store,
        workspace_document_store=SimpleNamespace(r2_bucket=object()))
    request = request_stub(
        method="POST", path_params={"file_id": "fil_synthetic"}, state=state)
    return asyncio.run(route(request)), restore


def test_project_file_restore_releases_a_stale_marker_and_goes_on(monkeypatch):
    unmark = Unmark()
    response, restore = _project(
        monkeypatch, project_file_routes.project_file_restore,
        marker=stale_marker(), unmark=unmark)
    assert len(unmark.calls) == 1 and len(restore.calls) == 1
    assert answer(response) == (404, "project_file_not_found")


def test_project_file_restore_keeps_a_fresh_marker(monkeypatch):
    unmark = Unmark()
    response, restore = _project(
        monkeypatch, project_file_routes.project_file_restore,
        marker=fresh_marker(), unmark=unmark)
    assert unmark.calls == [] and restore.calls == []
    assert answer(response)[1] == "project_file_purge_in_progress"


def test_project_file_delete_releases_a_stale_marker_and_goes_on(monkeypatch):
    unmark = Unmark()
    response, _ = _project(
        monkeypatch, project_file_routes.project_file_permanent_delete,
        marker=stale_marker(), unmark=unmark)
    assert len(unmark.calls) == 1
    assert response.status_code == 204


def test_project_file_delete_with_a_fresh_marker_behaves_as_before(monkeypatch):
    unmark = Unmark()
    response, _ = _project(
        monkeypatch, project_file_routes.project_file_permanent_delete,
        marker=fresh_marker(), unmark=unmark)
    assert unmark.calls == []
    assert response.status_code == 204   # a file without an original never used the claim


def test_project_file_delete_of_an_original_keeps_a_fresh_claim(monkeypatch):
    unmark = Unmark()
    marks = Unmark(result=False)
    response, _ = _project(
        monkeypatch, project_file_routes.project_file_permanent_delete,
        marker=fresh_marker(), unmark=unmark, media_type="extracted/pdf", mark=marks)
    assert unmark.calls == []
    assert len(marks.calls) == 1   # the claim itself still refuses
    assert answer(response)[1] == "project_file_purge_in_progress"


def _original_delete_fails(monkeypatch, unmark):
    monkeypatch.setattr(project_file_routes, "_original_exists", returns(True))
    monkeypatch.setattr(project_file_routes, "_r2_call", broken)
    monkeypatch.setattr(project_file_routes, "original_object_missing", returns_value(False))
    monkeypatch.setattr(
        project_file_routes, "_project_original_object_key", returns_value("object-key"))
    return _project(
        monkeypatch, project_file_routes.project_file_permanent_delete, marker=None,
        unmark=unmark, media_type="extracted/pdf")


def test_project_file_delete_unmark_failure_after_failed_original_delete_logs(
        monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=LOG):
        response, _ = _original_delete_fails(monkeypatch, Unmark(error=RuntimeError(BODY)))
    assert (response.status_code, response.body) == (
        project_file_routes._original_delete_failed().status_code,
        project_file_routes._original_delete_failed().body)
    entry = only_entry(
        caplog, LOG, event="project_file_routes",
        stage="project_file_permanent_delete_unmark_after_original_failed")
    assert entry["at"].endswith(":__call__")


def test_project_file_delete_unmark_success_after_failed_original_delete_is_silent(
        monkeypatch, caplog):
    unmark = Unmark()
    with caplog.at_level(logging.WARNING, logger=LOG):
        response, _ = _original_delete_fails(monkeypatch, unmark)
    assert response.status_code == project_file_routes._original_delete_failed().status_code
    assert len(unmark.calls) == 1
    assert_silent(caplog, LOG)
