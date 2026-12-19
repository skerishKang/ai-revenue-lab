"""#10034 12th batch (1/2): a "being deleted" marker nobody owns no longer blocks forever.

The helper treats a marker older than the retention purge's reclaim window as abandoned.
Restore and permanent delete release such a marker and go on; a fresh marker keeps its
old "being deleted" answer; a failed release is logged. Calendar and meeting records.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from types import SimpleNamespace

import pytest

from app import calendar_routes
from app import claw_meeting_routes
from app import purge_marker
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
    only_entry,
    request_stub,
    returns,
    returns_value,
)

HELPER_LOG = purge_marker._LOG.name


# --- the helper -----------------------------------------------------------------------

def test_marker_staleness_follows_the_retention_purge_window():
    stale = datetime.fromisoformat(stale_marker().replace("Z", "+00:00"))
    assert purge_marker.purging_marker_is_stale(stale_marker()) is True
    assert purge_marker.purging_marker_is_stale(stale) is True
    assert purge_marker.purging_marker_is_stale(stale.replace(tzinfo=None)) is True
    assert purge_marker.purging_marker_is_stale(fresh_marker()) is False
    for unreadable in (None, "", "not-a-time", 12345):
        assert purge_marker.purging_marker_is_stale(unreadable) is False


def test_release_stale_marker_answers_and_releases_only_stale_markers():
    released = Unmark()
    assert asyncio.run(purge_marker.release_stale_marker(
        None, released, event="e", stage="s")) is True
    assert asyncio.run(purge_marker.release_stale_marker(
        fresh_marker(), released, event="e", stage="s")) is False
    assert released.calls == []
    assert asyncio.run(purge_marker.release_stale_marker(
        stale_marker(), released, "arg", key="value", event="e", stage="s")) is True
    assert released.calls == [(("arg",), {"key": "value"})]
    assert asyncio.run(purge_marker.release_stale_marker(
        stale_marker(), None, event="e", stage="s")) is False
    assert asyncio.run(purge_marker.release_stale_marker(
        stale_marker(), Unmark(result=False), event="e", stage="s")) is False


def test_release_stale_marker_failure_is_logged_once_and_keeps_the_answer(caplog):
    with caplog.at_level(logging.WARNING, logger=HELPER_LOG):
        answered = asyncio.run(purge_marker.release_stale_marker(
            stale_marker(), Unmark(error=RuntimeError(BODY)),
            event="calendar_routes", stage="release_probe"))
    assert answered is False
    entry = only_entry(caplog, HELPER_LOG, event="calendar_routes", stage="release_probe")
    assert entry["at"].endswith(":__call__")


def test_release_stale_marker_without_a_marker_is_silent(caplog):
    with caplog.at_level(logging.WARNING, logger=HELPER_LOG):
        assert asyncio.run(purge_marker.release_stale_marker(
            "", Unmark(), event="e", stage="s")) is True
    assert_silent(caplog, HELPER_LOG)


def test_unmark_after_failure_logs_and_never_raises(caplog):
    with caplog.at_level(logging.WARNING, logger=HELPER_LOG):
        asyncio.run(purge_marker.unmark_after_failure(
            Unmark(error=RuntimeError(BODY)), "arg", event="meeting", stage="probe"))
        asyncio.run(purge_marker.unmark_after_failure(None, event="meeting", stage="skipped"))
    only_entry(caplog, HELPER_LOG, event="meeting", stage="probe")


# --- calendar (appointment and work log share one shape) ------------------------------

CALENDAR = {
    "appointment": SimpleNamespace(
        restore_route=calendar_routes.calendar_appointment_restore,
        delete_route=calendar_routes.calendar_appointment_permanent_delete,
        get="get_trashed_appointment", restore="restore_appointment",
        mark="mark_appointment_purging", unmark="unmark_appointment_purging",
        purge="purge_appointment", param="appointment_id",
        conflict="appointment_purge_in_progress", missing="appointment_not_found",
        name_mismatch="appointment_name_confirmation_failed",
        failed="appointment_mutation_failed"),
    "work_log": SimpleNamespace(
        restore_route=calendar_routes.calendar_work_log_restore,
        delete_route=calendar_routes.calendar_work_log_permanent_delete,
        get="get_trashed_work_log", restore="restore_work_log",
        mark="mark_work_log_purging", unmark="unmark_work_log_purging",
        purge="purge_work_log", param="log_id",
        conflict="work_log_purge_in_progress", missing="work_log_not_found",
        name_mismatch="work_log_name_confirmation_failed",
        failed="work_log_mutation_failed"),
}
KINDS = sorted(CALENDAR)


def _calendar(monkeypatch, kind, route, *, marker, unmark, mark=None, purge=None,
              name="Synthetic title"):
    spec = CALENDAR[kind]
    record = SimpleNamespace(title="Synthetic title", deleted_at=moment(), purging_at=marker)
    mark = mark or returns(True)
    purge = purge or returns(True)
    store = SimpleNamespace(**{
        spec.get: returns(record), spec.restore: returns(False), spec.mark: mark,
        spec.unmark: unmark, spec.purge: purge})
    monkeypatch.setattr(calendar_routes, "_require_owner", returns_value(USER))
    monkeypatch.setattr(calendar_routes, "_get_calendar_store", returns_value(store))
    monkeypatch.setattr(calendar_routes, "_resolve_memory_workspace", returns("ws_synthetic"))
    monkeypatch.setattr(calendar_routes, "_read_json_body", returns({"name": name}))
    request = request_stub(method="POST", path_params={spec.param: "id_synthetic"})
    return asyncio.run(route(request))


@pytest.mark.parametrize("kind", KINDS)
def test_calendar_restore_releases_a_stale_marker_and_goes_on(monkeypatch, kind):
    unmark = Unmark()
    response = _calendar(
        monkeypatch, kind, CALENDAR[kind].restore_route, marker=stale_marker(), unmark=unmark)
    assert len(unmark.calls) == 1
    assert answer(response) == (404, CALENDAR[kind].missing)  # reached the restore itself


@pytest.mark.parametrize("kind", KINDS)
def test_calendar_restore_keeps_a_fresh_marker(monkeypatch, kind):
    unmark = Unmark()
    response = _calendar(
        monkeypatch, kind, CALENDAR[kind].restore_route, marker=fresh_marker(), unmark=unmark)
    assert unmark.calls == []
    assert answer(response) == (409, CALENDAR[kind].conflict)


@pytest.mark.parametrize("kind", KINDS)
def test_calendar_delete_releases_a_stale_marker_and_goes_on(monkeypatch, kind):
    unmark = Unmark()
    response = _calendar(
        monkeypatch, kind, CALENDAR[kind].delete_route, marker=stale_marker(), unmark=unmark)
    assert len(unmark.calls) == 1
    assert response.status_code == 200


@pytest.mark.parametrize("kind", KINDS)
def test_calendar_delete_keeps_a_fresh_marker(monkeypatch, kind):
    unmark = Unmark()
    marks = Unmark()
    response = _calendar(
        monkeypatch, kind, CALENDAR[kind].delete_route, marker=fresh_marker(),
        unmark=unmark, mark=marks)
    assert unmark.calls == [] and marks.calls == []
    assert answer(response) == (409, CALENDAR[kind].conflict)


@pytest.mark.parametrize("kind", KINDS)
def test_calendar_delete_stale_marker_that_cannot_be_released_stays_refused(
        monkeypatch, kind, caplog):
    unmark = Unmark(error=RuntimeError(BODY))
    with caplog.at_level(logging.WARNING, logger=HELPER_LOG):
        response = _calendar(
            monkeypatch, kind, CALENDAR[kind].delete_route, marker=stale_marker(),
            unmark=unmark)
    assert answer(response) == (409, CALENDAR[kind].conflict)
    only_entry(
        caplog, HELPER_LOG, event="calendar_routes",
        stage=f"{kind}_permanent_delete_release_stale_marker")


@pytest.mark.parametrize("kind", KINDS)
def test_calendar_delete_unmark_failure_after_failed_purge_logs(monkeypatch, caplog, kind):
    spec = CALENDAR[kind]
    log = purge_marker._LOG.name
    # purge raises: the answer stays the mutation failure, the failed unmark is logged
    with caplog.at_level(logging.WARNING, logger=log):
        error_response = _calendar(
            monkeypatch, kind, spec.delete_route, marker=None,
            unmark=Unmark(error=RuntimeError(BODY)),
            purge=Unmark(error=RuntimeError(BODY)))
    assert answer(error_response) == (503, spec.failed)
    only_entry(caplog, log, event="calendar_routes",
               stage=f"{kind}_permanent_delete_unmark_after_error")
    caplog.clear()
    # purge answers "nothing purged": the answer stays not found, the failed unmark is logged
    with caplog.at_level(logging.WARNING, logger=log):
        missing_response = _calendar(
            monkeypatch, kind, spec.delete_route, marker=None,
            unmark=Unmark(error=RuntimeError(BODY)), purge=returns(False))
    assert answer(missing_response) == (404, spec.missing)
    only_entry(caplog, log, event="calendar_routes",
               stage=f"{kind}_permanent_delete_unmark_not_purged")


@pytest.mark.parametrize("kind", KINDS)
def test_calendar_delete_unmark_success_after_failed_purge_is_silent(monkeypatch, caplog, kind):
    unmark = Unmark()
    with caplog.at_level(logging.WARNING, logger=purge_marker._LOG.name):
        response = _calendar(
            monkeypatch, kind, CALENDAR[kind].delete_route, marker=None, unmark=unmark,
            purge=returns(False))
    assert answer(response) == (404, CALENDAR[kind].missing)
    assert len(unmark.calls) == 1
    assert_silent(caplog, purge_marker._LOG.name)


# --- meeting --------------------------------------------------------------------------

REF = "mtg_" + "0" * 32
TITLE = "Synthetic meeting"


def _meeting(monkeypatch, route, *, marker, unmark, mark=None, purge=None, title=TITLE):
    record = {"title": TITLE, "deleted_at": iso(moment()), "purging_at": marker}
    restore = Unmark(result=False)
    store = SimpleNamespace(
        get_trashed=returns(record), mark_meeting_purging=mark or returns("marked-at"),
        purge_meeting=purge or returns(True), unmark_meeting_purging=unmark,
        restore=restore, load=returns({"meeting_ref": REF}))
    monkeypatch.setattr(claw_meeting_routes, "_authority", returns((store, USER, "ws_synthetic")))
    monkeypatch.setattr(claw_meeting_routes, "_body", returns({"title": title}))
    request = request_stub(method="POST", path_params={"meeting_ref": REF})
    return asyncio.run(route(request)), restore


def test_meeting_restore_releases_a_stale_marker_with_its_own_stamp(monkeypatch):
    marker = stale_marker()
    unmark = Unmark()
    response, restore = _meeting(
        monkeypatch, claw_meeting_routes.claw_meeting_restore, marker=marker, unmark=unmark)
    assert [call[1]["purging_at"] for call in unmark.calls] == [marker]
    assert len(restore.calls) == 1
    assert answer(response) == (404, "meeting_not_found")


def test_meeting_restore_keeps_a_fresh_marker(monkeypatch):
    unmark = Unmark()
    response, restore = _meeting(
        monkeypatch, claw_meeting_routes.claw_meeting_restore, marker=fresh_marker(),
        unmark=unmark)
    assert unmark.calls == []
    assert len(restore.calls) == 1
    assert answer(response) == (404, "meeting_not_found")


def test_meeting_delete_releases_a_stale_marker_and_goes_on(monkeypatch):
    marker = stale_marker()
    unmark = Unmark()
    response, _ = _meeting(
        monkeypatch, claw_meeting_routes.claw_meeting_permanent_delete,
        marker=marker, unmark=unmark)
    assert [call[1]["purging_at"] for call in unmark.calls] == [marker]
    assert response.status_code == 200


def test_meeting_delete_keeps_a_fresh_marker(monkeypatch):
    unmark = Unmark()
    response, _ = _meeting(
        monkeypatch, claw_meeting_routes.claw_meeting_permanent_delete,
        marker=fresh_marker(), unmark=unmark)
    assert unmark.calls == []
    assert answer(response) == (409, "meeting_purge_in_progress")


def test_meeting_delete_unmark_failure_after_failed_purge_logs(monkeypatch, caplog):
    log = purge_marker._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        error_response, _ = _meeting(
            monkeypatch, claw_meeting_routes.claw_meeting_permanent_delete, marker=None,
            unmark=Unmark(error=RuntimeError(BODY)), purge=Unmark(error=RuntimeError(BODY)))
    assert answer(error_response) == (503, "meeting_records_unavailable")
    only_entry(caplog, log, event="claw_meeting_routes",
               stage="meeting_permanent_delete_unmark_after_error")
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=log):
        missing_response, _ = _meeting(
            monkeypatch, claw_meeting_routes.claw_meeting_permanent_delete, marker=None,
            unmark=Unmark(error=RuntimeError(BODY)), purge=returns(False))
    assert answer(missing_response) == (503, "meeting_records_unavailable")
    only_entry(caplog, log, event="claw_meeting_routes",
               stage="meeting_permanent_delete_unmark_not_purged")


def test_meeting_delete_unmark_success_after_failed_purge_is_silent(monkeypatch, caplog):
    unmark = Unmark()
    with caplog.at_level(logging.WARNING, logger=purge_marker._LOG.name):
        response, _ = _meeting(
            monkeypatch, claw_meeting_routes.claw_meeting_permanent_delete, marker=None,
            unmark=unmark, purge=returns(False))
    assert answer(response) == (503, "meeting_records_unavailable")
    assert len(unmark.calls) == 1
    assert_silent(caplog, purge_marker._LOG.name)
