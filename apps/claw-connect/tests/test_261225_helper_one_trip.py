"""#9124: the helper starts by the stop state that came with the job, and sends what it has to report together.

The doors are stand-ins that record what the helper sent; the round against the real queue and Chat is
apps/padiem-mesh-queue/tests/test_261225_helper_one_trip_e2e.py. The shape is section 27 of
PADIEM_PC_HELPER_DIRECT_9124.md.
"""
from __future__ import annotations

import base64
import hashlib
import json
import sys
import threading
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

sys.path.insert(0, str(Path(__file__).resolve().parent))
from claw_connect import helper_direct_jobs as direct
from claw_connect import helper_one_trip as one_trip
from claw_connect.helper_direct_jobs import JobRun
from test_9124_helper_direct_jobs import DISPATCH, NOW, OUTPUT, Door, _answer, _frames, _job, _jobs, _ok_frames

STOPPABLE = {"cancel_poll_url": "https://chat.invalid/cancel", "cancel_token": "a" * 64}


class Clock:
    """The two clocks a job's age is told by."""

    def __init__(self):
        self.steady, self.wall = 100.0, 1_000_000.0

    def monotonic(self):
        return self.steady

    def time(self):
        return self.wall

    def on(self, seconds, *, asleep=False):
        self.wall += seconds
        self.steady += 0 if asleep else seconds


@pytest.fixture
def clock(monkeypatch):
    made = Clock()
    monkeypatch.setattr(one_trip, "time", made)
    return made


class Server:
    """The front door: the stop read and the reports, each request kept."""

    def __init__(self, *, stopped=False, answers=()):
        self.stopped, self.answers = stopped, list(answers)
        self.asked, self.reports, self.first = [], [], threading.Event()
        self.hold = None

    def __call__(self, path, headers, body):
        if path != direct.REPORT_PATH:
            self.asked.append(json.loads(body))
            return _answer(200, {"ok": True, "cancelled": self.stopped}) if self.stopped is not None else _answer(503)
        self.reports.append((int(headers["X-Padiem-Report-Seq"]), headers, body))
        self.first.set()
        if self.hold is not None:
            assert self.hold.wait(10)
        said = json.loads(body)
        count = len(said["reports"]) if said["kind"] == "bundle" else 1
        if self.answers:
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            if answer is not None:
                return answer
        ends = json.loads(said["reports"][-1])["kind"] == "final" if said["kind"] == "bundle" else said["kind"] == "final"
        return _answer(200, {"ok": True, "released": True} if ends else {
            "ok": True, "received": "accepted", "next_seq": self.reports[-1][0] + count, "released": False,
            **({"cancelled": self.stopped is True} if said["kind"] == "bundle" else {})})

    def told(self):
        """(first number, the texts) of every request; a report sent alone is a text of its own."""
        return [(seq, json.loads(body)["reports"] if json.loads(body)["kind"] == "bundle" else body.decode())
                for seq, _, body in self.reports]


def _taken(word, server, *, arrives=lambda: None, **more):
    """A job as the jobs door hands it over, and the door it came through."""
    job = {**_job(), **STOPPABLE, **more, **({} if word is None else {"one_trip": word})}

    def take(path, headers, body):
        arrives()
        return _answer(200, {"ok": True, "job": job, "server_time": NOW})

    door = Door(fallback=take)
    jobs = _jobs(take=door, report=server)
    jobs._files = jobs._commands = True
    word_, taken, _ = jobs.take()
    assert word_ == "job" and door.seen[0][1]["X-Padiem-Device-One-Trip"] == "1"
    return jobs, taken


def _ran(jobs, job, execute, **more):
    return JobRun(job, jobs=jobs, execute=execute, request=object(), wait=lambda seconds: False, clock=lambda: NOW,
                  **more).run()


def _all_at_once(server, frames=None):
    """A job that has said everything before the server answered its first word."""
    server.hold = threading.Event()

    def execute(request, sink):
        frames_ = frames or _ok_frames(stderr=b"warn")
        sink.send(frames_[0])
        assert server.first.wait(10)
        for frame in frames_[1:]:
            sink.send(frame)
        server.hold.set()
    return execute


# -- the stop state ------------------------------------------------------------------------------------
@pytest.mark.parametrize("strict", [False, True])
def test_a_fresh_word_is_the_stop_read_and_the_server_is_not_asked(clock, strict):
    server, started = Server(), []
    jobs, job = _taken({"good_for": 5, "cancelled": False}, server)
    clock.on(4.9)
    assert _ran(jobs, job, lambda request, sink: started.append(1) or _frames(*_ok_frames())(request, sink),
                strict_start=strict) == "released"
    assert started == [1] and server.asked == []


@pytest.mark.parametrize("strict", [False, True])
def test_a_job_that_was_stopped_already_is_not_started_and_says_only_that(clock, strict):
    server, started = Server(), []
    jobs, job = _taken({"good_for": 5, "cancelled": True}, server)
    assert _ran(jobs, job, lambda *_: started.append(1), strict_start=strict) == "released"
    (seq, texts), = server.told()
    assert started == [] and server.asked == [] and seq == 1 and len(texts) == 1
    assert (json.loads(texts[0])["kind"], json.loads(texts[0])["status"]) == ("final", "cancelled")


def _asked_as_before(server, jobs, job):
    started = []
    server.stopped = True                                        # what the server says when it is asked now
    assert _ran(jobs, job, lambda *_: started.append(1)) == "released"
    assert len(server.asked) == 1 and started == []


@pytest.mark.parametrize("age, asleep", [(5, False), (3600, True), (5, True)])
def test_an_old_word_is_not_used_and_sleep_counts(clock, age, asleep):
    server = Server()
    jobs, job = _taken({"good_for": 5, "cancelled": False}, server)
    clock.on(age, asleep=asleep)
    _asked_as_before(server, jobs, job)


@pytest.mark.parametrize("asleep", [False, True])
def test_the_age_counts_from_when_the_ask_was_sent_not_from_when_the_answer_came(clock, asleep):
    server = Server()
    jobs, job = _taken({"good_for": 5, "cancelled": False}, server, arrives=lambda: clock.on(6, asleep=asleep))
    _asked_as_before(server, jobs, job)


def test_a_wall_clock_that_was_set_back_does_not_make_a_word_young_again(clock):
    server = Server()
    jobs, job = _taken({"good_for": 5, "cancelled": False}, server)
    clock.on(6)
    clock.wall -= 3600
    _asked_as_before(server, jobs, job)


@pytest.mark.parametrize("word", [
    {"good_for": 5}, None, {}, {"cancelled": False}, {"good_for": "5", "cancelled": False}, {"good_for": True, "cancelled": False},
    {"good_for": 5, "cancelled": None}, {"good_for": 5, "cancelled": 0}, {"good_for": 5, "cancelled": False, "more": 1}, "no"])
def test_without_a_clear_word_the_server_is_asked(clock, word):
    server = Server()
    jobs, job = _taken(word, server)
    _asked_as_before(server, jobs, job)


@pytest.mark.parametrize("bytes_later", [
    {"input": {"sha256": "a" * 64}},
    {"file_op": {"op": "write_large"}, "file_data": {}}])
def test_a_job_whose_bytes_are_fetched_first_asks_the_server(clock, bytes_later):
    jobs, job = _taken({"good_for": 5, "cancelled": False}, server := Server(), **bytes_later)
    assert jobs.cancel_state(job) == "running" and len(server.asked) == 1


def test_the_word_answers_one_stop_read_and_the_next_one_is_asked(clock):
    server = Server()
    jobs, job = _taken({"good_for": 5, "cancelled": False}, server)
    assert (jobs.cancel_state(job), len(server.asked)) == ("running", 0)
    server.stopped = True
    assert (jobs.cancel_state(job), jobs.cancel(job), len(server.asked)) == ("cancelled", True, 2)


# -- the reports ------------------------------------------------------------------------------------------
def test_started_goes_first_and_the_rest_follows_in_one_request_with_the_texts_it_would_have_alone(clock):
    alone, together = Server(), Server()
    jobs, job = _taken(None, alone)
    assert _ran(jobs, job, _all_at_once(alone)) == "released"
    assert [seq for seq, _ in alone.told()] == [1, 2, 3, 4] and len(alone.asked) == 1
    singles = [text for _, text in alone.told()]
    assert all(type(text) is str for text in singles)            # without the word nothing is sent together

    jobs, job = _taken({"good_for": 5, "cancelled": False}, together)
    assert _ran(jobs, job, _all_at_once(together)) == "released"
    assert together.told() == [(1, singles[:1]), (2, singles[1:])] and together.asked == []
    for seq, headers, body in together.reports:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(headers["X-Padiem-Device-Public-Key"])).verify(
            bytes.fromhex(headers["X-Padiem-Report-Proof"]), direct.report_message(
                DISPATCH, seq, headers["X-Padiem-Device-Time"], headers["X-Padiem-Device-Nonce"],
                hashlib.sha256(body).hexdigest()))


def test_after_the_end_was_taken_only_the_end_is_sent_again_in_its_own_text(clock):
    taken = _answer(200, {"ok": True, "received": "accepted", "next_seq": 5, "released": False})
    server = Server(answers=[None, taken])
    jobs, job = _taken({"good_for": 5, "cancelled": False}, server)
    assert _ran(jobs, job, _all_at_once(server)) == "released"
    first, rest, again = server.told()
    assert again == (4, rest[1][-1])


@pytest.mark.parametrize("lost", [OSError("reset"), _answer(503), _answer(429, retry_after="1")])
def test_a_bundle_whose_answer_was_lost_is_sent_again_as_it_was_with_a_new_nonce(clock, lost):
    server = Server(answers=[None, lost])
    jobs, job = _taken({"good_for": 5, "cancelled": False}, server)
    assert _ran(jobs, job, _all_at_once(server)) == "released"
    (_, one), (_, two) = server.told()[1:]
    assert one == two and len(server.reports) == 3
    assert len({headers["X-Padiem-Device-Nonce"] for _, headers, _ in server.reports}) == 3


@pytest.mark.parametrize("status, code", [(400, "helper_report_invalid"), (413, "helper_report_too_large")])
@pytest.mark.parametrize("at", [0, 1], ids=["the first", "a later one"])
def test_a_bundle_that_is_refused_goes_one_by_one_in_the_same_texts_to_the_jobs_end(clock, status, code, at):
    refused = _answer(status, {"ok": False, "error": {"code": code}})
    server = Server(answers=[None] * at + [refused])
    jobs, job = _taken({"good_for": 5, "cancelled": False}, server)
    assert _ran(jobs, job, _all_at_once(server)) == "released"
    told = server.told()
    texts = told[0][1] + (told[1][1] if at else [])
    assert told[at + 1:][0] == (at + 1, texts[at])
    assert [seq for seq, _ in told[at + 1:]] == list(range(at + 1, 5))
    assert all(type(text) is str for _, text in told[at + 1:])


def test_any_other_refusal_ends_the_reporting_as_it_does_for_one_report(clock):
    for answer, word in ((_answer(404, {"ok": False, "error": {"code": "not_found"}}), "refused"),
                         (_answer(409, {"ok": False, "error": {"code": "helper_report_stale_attempt"}, "next_seq": 1}), "stale_attempt")):
        server = Server(answers=[answer])
        jobs, job = _taken({"good_for": 5, "cancelled": False}, server)
        assert _ran(jobs, job, _frames(*_ok_frames())) == word and len(server.reports) == 1


def test_an_inbox_that_lost_everything_gets_it_all_from_where_it_asks(clock):
    behind = _answer(409, {"ok": False, "error": {"code": "helper_report_out_of_order"}, "next_seq": 1})
    server = Server(answers=[None, behind])
    jobs, job = _taken({"good_for": 5, "cancelled": False}, server)
    assert _ran(jobs, job, _all_at_once(server)) == "released"
    first, rest, again = server.told()
    assert again == (1, first[1] + rest[1])


def test_a_stop_in_the_answer_to_the_first_word_ends_the_running_job(clock):
    server = Server(stopped=True)
    jobs, job = _taken({"good_for": 5, "cancelled": False}, server)
    heard = []

    def execute(request, sink):
        sink.send({"status": "started"})
        heard.append(sink.stop.wait(10))
        sink.send({"status": "cancelled"})

    assert _ran(jobs, job, execute) == "released"
    assert heard == [True] and server.asked == []


def test_no_request_is_longer_than_one_full_piece_needs_and_nothing_is_cut(clock):
    stdout = OUTPUT * (direct.REPORT_PIECE_BYTES * 5 // 2 // len(OUTPUT))
    server = Server()
    jobs, job = _taken({"good_for": 5, "cancelled": False}, server)
    small = [{"status": "stdout", "data_b64": base64.b64encode(OUTPUT).decode()}] * 40
    frames = [{"status": "started"}, *small, *_ok_frames(stdout=stdout)[1:]]
    assert _ran(jobs, job, _all_at_once(server, frames)) == "released"
    texts = [json.loads(text) for _, part in server.told() for text in part]
    assert b"".join(base64.b64decode(text["data"]) for text in texts if text["kind"] == "stdout") == OUTPUT * 40 + stdout
    alone = max(len(json.dumps(json.dumps(text, separators=(",", ":")))) for text in texts) + len('{"kind":"bundle","reports":[]}')
    assert max(len(body) for _, _, body in server.reports) <= alone + 40
    assert len(server.reports) < len(texts) / 5
