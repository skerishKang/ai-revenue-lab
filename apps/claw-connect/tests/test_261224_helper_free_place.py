"""#9124 - a job whose final report was taken gives its place back; its result waits beside the jobs.

The door and the report inbox are the stand-ins of test_9124_helper_direct_jobs. Every wait here ends
by itself: a round that hangs fails its test instead of the run.
"""
from __future__ import annotations

import json
import threading
import time

import pytest

from claw_connect import helper_direct_jobs as direct
from claw_connect.helper_direct_jobs import DirectHelper
from test_9124_helper_direct_jobs import NOW, SECRET, Door, _answer, _frames, _job, _jobs, _ok_frames


def _name(index):
    return "dsp_" + format(index, "032x")


def _until(true, what):
    end = time.monotonic() + 15
    while not true():
        assert time.monotonic() < end, what
        time.sleep(0.01)


class Pc:
    """One helper, its queue of jobs and an inbox that keeps a result only when told to."""

    def __init__(self, total, *, limit=2, execute=None, jobs=None, final=None):
        self.waiting = jobs or [_job(_name(index)) for index in range(total)]
        self.kept = threading.Event()
        self.seen = []
        self.final = final
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.clock = NOW
        jobs = _jobs(take=Door(fallback=self._take), report=Door(fallback=self._report))
        jobs.door.now = lambda: self.clock
        self.helper = DirectHelper(
            door=jobs.door, jobs=jobs, secret=SECRET, limit=limit, execute=execute or _frames(*_ok_frames()),
            job_wait=lambda seconds: self.stop.wait(0.02))
        self.thread = threading.Thread(
            target=self.helper.run, args=(self.stop,), kwargs={"wait": lambda s: self.stop.wait(0.01)}, daemon=True)

    def _take(self, path, headers, body):
        job = self.waiting.pop(0) if self.waiting else None
        return _answer(200, {"ok": True, "job": job, "server_time": NOW})

    def _report(self, path, headers, body):
        job, seq, kind = headers[direct.DISPATCH_HEADER], int(headers[direct.SEQ_HEADER]), json.loads(body)["kind"]
        with self.lock:
            before = sum(1 for one in self.seen if one[0] == job and one[2] == "final")
            self.seen.append((job, seq, kind))
        if kind == "final" and self.final is not None:
            special = self.final(before)
            if special is not None:
                return special
        return _answer(200, {"ok": True, "received": "accepted", "next_seq": seq + 1,
                             "released": kind == "final" and before > 0 and self.kept.is_set()})

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.helper.stop_runs()
        self.thread.join(15)
        assert not self.thread.is_alive()


def test_results_nobody_kept_yet_do_not_hold_the_next_jobs_back():
    now, peak, lock = [0], [0], threading.Lock()

    def execute(request, sink):
        with lock:
            now[0] += 1
            peak[0] = max(peak[0], now[0])
        time.sleep(0.02)
        with lock:
            now[0] -= 1
        _frames(*_ok_frames())(request, sink)

    with Pc(7, limit=2, execute=execute) as pc:
        _until(lambda: pc.helper.taken == 7, "the jobs behind a full set of waiting results")
        assert pc.helper.finished == 0 and pc.helper.running() == 7     # none dropped before it is kept
        assert peak[0] <= 2
        pc.kept.set()
        _until(lambda: pc.helper.finished == 7, "every result kept")
    assert {job for job, _, kind in pc.seen if kind == "final"} == {_name(index) for index in range(7)}


def test_long_results_keep_their_places_until_they_are_kept(monkeypatch):
    monkeypatch.setattr(direct, "PLACE_OF_WAITING", 100)
    with Pc(5, limit=2) as pc:
        _until(lambda: pc.helper.taken == 2 and all(run.told for run in pc.helper._runs.values()), "two told")
        time.sleep(0.3)
        assert pc.helper.taken == 2 and pc.helper.finished == 0
        pc.kept.set()
        _until(lambda: pc.helper.finished == 5, "the rest, one place after another")


def test_what_waits_is_weighed_together(monkeypatch):
    with Pc(1, limit=1) as pc:
        _until(lambda: pc.helper._runs and all(run.told for run in pc.helper._runs.values()), "one told")
        size = sum(map(len, next(iter(pc.helper._runs.values()))._bodies))
    monkeypatch.setattr(direct, "PLACE_OF_WAITING", size * 2)
    with Pc(9, limit=2) as pc:
        # Half a place each: a third fits beside two halves, a fifth does not fit beside four.
        _until(lambda: pc.helper.taken == 4 and all(run.told for run in pc.helper._runs.values()), "four told")
        time.sleep(0.3)
        assert pc.helper.taken == 4


def test_a_child_that_has_not_ended_keeps_its_place_after_its_final():
    leave = threading.Event()

    def execute(request, sink):
        _frames(*_ok_frames())(request, sink)
        leave.wait(15)

    with Pc(2, limit=1, execute=execute) as pc:
        _until(lambda: any(kind == "final" for _, _, kind in list(pc.seen)), "the final")
        time.sleep(0.2)
        assert pc.helper.taken == 1
        leave.set()
        _until(lambda: pc.helper.taken == 2, "the place of the ended child")


def test_a_waiting_result_is_sent_again_from_the_piece_the_server_asks_for():
    lost = _answer(409, {"ok": False, "error": {"code": "helper_report_out_of_order"}, "next_seq": 1})
    with Pc(1, final=lambda before: lost if before == 1 else None) as pc:
        pc.kept.set()
        _until(lambda: pc.helper.finished == 1, "the result, sent again and kept")
    assert [seq for _, seq, _ in pc.seen] == [1, 2, 3, 3, 1, 3]


def test_stopping_the_helper_ends_what_waits_and_an_expired_result_is_given_up():
    with Pc(3) as pc:
        _until(lambda: pc.helper.taken == 3, "three waiting")
    _until(lambda: pc.helper.running() == 0, "nothing left after the stop")
    with Pc(1, jobs=[_job(expires="2025-12-06T05:46:41Z")]) as pc:      # NOW + 1 s
        _until(lambda: pc.helper.running() and all(run.told for run in pc.helper._runs.values()), "told")
        pc.clock = NOW + 5
        _until(lambda: pc.helper.finished == 1, "the expired one let go")


def test_a_job_offered_again_while_its_result_waits_does_not_run_again():
    ran = []

    def execute(request, sink):
        ran.append(1)
        _frames(*_ok_frames())(request, sink)

    with Pc(2, jobs=[_job(), _job()], execute=execute) as pc:
        _until(lambda: not pc.waiting, "both offers")
        time.sleep(0.2)
        assert len(ran) == 1 and pc.helper.taken == 1


def test_the_status_file_counts_what_runs_and_what_waits(tmp_path):
    pc = Pc(3, limit=2)
    pc.helper._status_path = tmp_path / "status.json"

    def recorded():
        try:
            return json.loads(pc.helper._status_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    with pc:
        _until(lambda: (recorded().get("running"), recorded().get("waiting")) == (0, 3), "three waiting")
