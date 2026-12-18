"""#10034 B-middle — the two stop reads in the direct helper log a swallowed failure.

Only the exception kind and place are recorded, never the message; the answer each
site gave before is unchanged and a normal read writes no line.
"""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

from claw_connect import helper_direct_jobs as direct
from claw_connect.helper_door_client import DoorAnswer
from claw_connect.swallowed_failure_log import log_swallowed_failure

SECRET = "fixture-secret-message-must-not-be-logged"
JOB = {"dispatch_id": "dsp_" + "a" * 32,
       "cancel_poll_url": "https://chat.invalid/cancel",
       "cancel_token": "a" * 64}


def _entries(caplog):
    return [record for record in caplog.records if record.name == direct._LOG.name]


def _fields(record):
    message = record.getMessage()
    assert SECRET not in message
    payload = json.loads(message)
    assert set(payload) == {"event", "stage", "exception", "at"}
    return payload


def test_the_log_line_names_the_four_fields_and_never_the_message():
    logger = logging.getLogger("claw_connect.test_10034.helper")
    records = []

    class _Capture(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = _Capture()
    logger.addHandler(handler)
    logger.setLevel(logging.WARNING)
    try:
        def broken():
            raise ValueError(SECRET)

        try:
            broken()
        except ValueError as exc:
            log_swallowed_failure(logger, event="fixture_event", stage="fixture_stage", exc=exc)
    finally:
        logger.removeHandler(handler)
    assert len(records) == 1
    payload = json.loads(records[0].getMessage())
    assert set(payload) == {"event", "stage", "exception", "at"}
    assert payload["event"] == "fixture_event"
    assert payload["stage"] == "fixture_stage"
    assert payload["exception"] == "ValueError"
    assert payload["at"].endswith(":broken")
    assert SECRET not in records[0].getMessage()


def test_cancel_flag_failure_logs_once_and_keeps_false(caplog):
    def broken_post(path, headers, body):
        raise RuntimeError(SECRET)

    jobs = direct.JobsDoor(door=None, key=None, take_post=None, report_post=broken_post)
    caplog.set_level(logging.WARNING, logger=direct._LOG.name)
    assert jobs.cancel(JOB) is False
    entries = _entries(caplog)
    assert len(entries) == 1
    fields = _fields(entries[0])
    assert fields["event"] == "helper_direct_jobs"
    assert fields["stage"] == "cancel_flag"
    assert fields["exception"] == "RuntimeError"
    assert fields["at"].endswith(":broken_post")


def test_cancel_flag_normal_answers_log_nothing(caplog):
    caplog.set_level(logging.WARNING, logger=direct._LOG.name)
    for cancelled, expected in ((False, False), (True, True)):
        answer = DoorAnswer(200, {}, json.dumps({"ok": True, "cancelled": cancelled}).encode())
        jobs = direct.JobsDoor(
            door=None, key=None, take_post=None, report_post=lambda *args, answer=answer: answer)
        assert jobs.cancel(JOB) is expected
    assert _entries(caplog) == []


def test_cancel_check_failure_logs_once_and_keeps_false(caplog):
    calls = []

    class _Jobs:
        def cancel(self, job):
            calls.append(job)
            raise RuntimeError(SECRET)

    caplog.set_level(logging.WARNING, logger=direct._LOG.name)
    run = SimpleNamespace(_jobs=_Jobs(), _cancel_job=JOB)
    assert direct.JobRun._is_cancelled(run) is False
    assert calls == [JOB]
    entries = _entries(caplog)
    assert len(entries) == 1
    fields = _fields(entries[0])
    assert fields["event"] == "helper_direct_jobs"
    assert fields["stage"] == "cancel_check"
    assert fields["exception"] == "RuntimeError"
    assert fields["at"].endswith(":cancel")


@pytest.mark.parametrize("answer, expected", [(True, True), (False, False), (None, False)])
def test_cancel_check_normal_answers_log_nothing(caplog, answer, expected):
    class _Jobs:
        def cancel(self, job):
            return answer

    caplog.set_level(logging.WARNING, logger=direct._LOG.name)
    run = SimpleNamespace(_jobs=_Jobs(), _cancel_job=JOB)
    assert direct.JobRun._is_cancelled(run) is expected
    assert _entries(caplog) == []
