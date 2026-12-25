"""One line says where a helper job's time went, when its result is kept (pc_helper_roundtrip).

The line itself is checked on its own; that it is written once for a kept job, by whoever kept it, is
checked against the real queue, Chat routes and executor that test_9124_helper_commands puts together.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re

import pytest

from pc_helper_roundtrip import roundtrip_line
from test_261224_chat_direct_result import _executor, _job, _start
from test_9124_helper_commands import NODE, OWNER, _run, make_loop  # noqa: F401

DISPATCH = "dsp_0123456789abcdef0123456789abcdef"
AT = datetime(2026, 12, 25, 3, 0, 0, tzinfo=timezone.utc)
LINE = re.compile(
    r"^pc_helper_roundtrip dispatch=([0-9a-f]{8}) by=(chat|executor) outcome=(\w+) pickup_ms=(\d+|-) "
    r"pre_run_ms=(\d+|-) run_ms=(\d+|-) store_ms=(\d+|-) reports=(\d+|-)$", re.M)


def _stamp(seconds):
    return (AT + timedelta(seconds=seconds)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _times(**change):
    return {"assigned_at": _stamp(0), "taken_at": _stamp(3.2), "first_at": _stamp(8.8), "last_at": _stamp(12.5),
            "next_seq": 4, **change}


def test_the_line_says_each_step_in_milliseconds_and_the_number_of_reports():
    line = roundtrip_line(DISPATCH, _times(), by="chat", outcome="done", kept_at=AT + timedelta(seconds=17))
    assert line == ("pc_helper_roundtrip dispatch=01234567 by=chat outcome=done pickup_ms=3200 "
                    "pre_run_ms=5600 run_ms=3700 store_ms=4500 reports=3")
    assert LINE.fullmatch(line)


@pytest.mark.parametrize("change, field", [
    ({"taken_at": None}, "pickup_ms=- pre_run_ms=- run_ms=3700"),
    ({"first_at": "not a time"}, "pre_run_ms=- run_ms=- store_ms=4500"),
    ({"taken_at": _stamp(-1)}, "pickup_ms=- pre_run_ms=9800"),        # an end before its start
    ({"next_seq": None}, "reports=-"),
    ({"next_seq": True}, "reports=-"),
])
def test_a_time_that_is_missing_or_runs_backwards_is_a_dash_and_the_rest_is_still_said(change, field):
    line = roundtrip_line(DISPATCH, _times(**change), by="executor", outcome="failed",
                          kept_at=AT + timedelta(seconds=17))
    assert LINE.fullmatch(line) and field in line


def test_a_time_without_a_zone_and_one_given_as_a_moment_are_read_as_the_queue_writes_them():
    times = _times(assigned_at="2026-12-25T03:00:00.000", taken_at=AT + timedelta(seconds=1))
    assert "pickup_ms=1000 " in roundtrip_line(DISPATCH, times, by="chat", outcome="done", kept_at=AT)


def _lines(capsys):
    return LINE.findall(capsys.readouterr().out)


def test_a_job_the_chat_host_keeps_gets_one_line_with_its_times_and_nobodys_name(make_loop, capsys):
    async def run():
        loop, key = await _start(make_loop)
        dispatch_id = await _job(loop, key)
        answers, seq, final = await loop.run_job(key, dispatch_id)
        assert answers[-1].json() == {"ok": True, "released": True}
        # The same final again is answered the same way and says nothing more.
        assert (await loop.report(key, dispatch_id, seq, final)).json() == {"ok": True, "released": True}
        await loop.client.aclose()
        return dispatch_id, seq

    dispatch_id, seq = _run(run())
    out = capsys.readouterr().out
    (job, by, outcome, pickup, pre_run, ran, store, reports), = LINE.findall(out)
    assert (job, by, outcome, reports) == (dispatch_id[4:12], "chat", "done", str(seq))
    # Given and taken are read from one clock, first and final report from one clock.
    assert pickup.isdecimal() and ran.isdecimal()
    line = [line for line in out.splitlines() if line.startswith("pc_helper_roundtrip")][0]
    assert not any(word in line for word in (dispatch_id, OWNER, NODE))


def test_a_job_the_executor_keeps_gets_the_same_line_in_its_name(make_loop, capsys):
    async def run():
        loop, key = await _start(make_loop, on=False)
        dispatch_id = await _job(loop, key)
        answers, seq, final = await loop.run_job(key, dispatch_id)
        assert answers[-1].json()["released"] is False and _lines(capsys) == []      # not kept yet: no line
        assert (await _executor(loop))["ok"] is True
        await loop.client.aclose()
        return dispatch_id, seq

    dispatch_id, seq = _run(run())
    (job, by, outcome, _, _, _, _, reports), = _lines(capsys)
    assert (job, by, outcome, reports) == (dispatch_id[4:12], "executor", "done", str(seq))
