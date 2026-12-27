"""A new command's launch brings back a look at the job that already runs, so that look is not sent.

The line, the watch loop and the scripts are the real ones. The PC is a stand-in with one console that
refuses overlapping exchanges, and Windows PowerShell where there is one.
"""
from __future__ import annotations

import base64
import re
import secrets
import shutil
import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from kagent import local_agent_mesh_carried_look as carried
from kagent import local_agent_meshcentral_detached as detached
from kagent.local_agent_mesh_concurrency import console_line
from kagent.local_agent_meshcentral_command_port import MeshCentralCommandOutcome, parse_transcript
from kagent.local_agent_oracle_background_shell import run_dispatch_command

WAIT = 10.0  # every blocking wait here ends by this bound
RUNNING, FINISHED = b"PADIEM_DETACHED:running\r\n", b"PADIEM_DETACHED:finished\r\n"
JOB = re.compile(r"Padiem-Shell-(dsp_[0-9a-f]{32})")
MARK = re.compile(r"'(PADIEM_LOOK:[0-9a-f]{32}:)'")


def ending(tag, text=b"done", code=0):
    return (FINISHED + b"PADIEM_B64=" + tag.encode() + b":" + base64.b64encode(text)
            + b"\r\n__PADIEM_EXIT__%d\r\n" % code)


class Pc:
    """One PC. ``answer(job)`` is what a look at that job says right now."""

    _host_tag = None

    def __init__(self):
        self.said, self.sent, self.busy = {}, [], threading.Lock()
        self.launching, self.go = threading.Event(), threading.Event()
        self.spoil = None

    def run_command(self, *, command, deliver_as_file=False, **_options):
        assert self.busy.acquire(blocking=False), "the PC drops an exchange that arrives while it is busy"
        try:
            jobs, mark = JOB.findall(command), MARK.search(command)
            kind = "launch" if deliver_as_file else "stop" if "$flag=" in command or "taskkill" in command else "look"
            self.sent.append((kind, jobs[0], jobs[-1] if mark else None))
            if kind != "launch":
                return MeshCentralCommandOutcome("exited", 0, self.said[jobs[0]])
            if len(self.sent) > 1:
                self.launching.set()
                assert self.go.wait(WAIT)
            reply = self.said[jobs[0]]
            if mark:
                reply += mark[1].encode() + base64.b64encode(self.said[jobs[-1]]) + b":end\r\n"
                reply = self.spoil(reply) if self.spoil else reply
            return MeshCentralCommandOutcome("exited", 0, reply)
        finally:
            self.busy.release()


class Member:
    """The executor's side of one PC, with real locks and real watch threads."""

    def __init__(self, monkeypatch, pc):
        monkeypatch.setattr(detached, "POLL_INTERVAL_SECONDS", 0.05)
        self.pc, self.node, worker = pc, "node//" + secrets.token_hex(8), threading.Lock()
        until = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
        def worker_of_the_pool():
            """Every worker has a command port of its own; the PC's locks are the process's."""
            port = SimpleNamespace(run_command=lambda **options: pc.run_command(**options), _host_tag=None)
            return SimpleNamespace(
                _command_port=port, _console_lock=console_line, _node_execution_lock=lambda _dispatch: worker,
                _post=lambda _path, fields: (200, {"claimed_until": until, "console_released": "console_released" in fields}),
                active_dispatch_ids=lambda: ())

        self.worker = worker_of_the_pool
        self.executor = worker_of_the_pool()
        self.results = {}

    def start(self, name, says, *, system=False, cancel=lambda: False):
        executor = self.executor
        dispatch = SimpleNamespace(
            dispatch_id="dsp_" + secrets.token_hex(16), nonce=secrets.token_hex(16), node_ref=self.node,
            owner_ref="owner", device_id="device", shell_detached=True, system_shell_detached=system)
        tag = detached.detached_envelope_tag(dispatch.dispatch_id, dispatch.nonce)
        self.pc.said[dispatch.dispatch_id] = says(tag) if callable(says) else says

        def run():
            self.results[name] = run_dispatch_command(
                executor, dispatch, renew_path="/renew", command="Write-Output fixture",
                cancel_probe=cancel, phase_observer=lambda *_a, **_k: None)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return SimpleNamespace(id=dispatch.dispatch_id, tag=tag, thread=thread)

    def looked_at(self, job, times):
        end = time.monotonic() + WAIT
        while sum(kind == "look" and one == job.id for kind, one, _ in self.pc.sent) < times:
            assert time.monotonic() < end
            time.sleep(0.005)

    def during_a_launch(self, job, change, *, says=lambda tag: ending(tag, b"short")):
        """Another command starts while ``job`` runs; ``change`` happens while that launch is on the PC."""
        self.looked_at(job, 1)
        other = self.start("short", says)
        assert self.pc.launching.wait(WAIT)
        time.sleep(0.2)  # the running job's next look asks now and waits
        before = len(self.pc.sent)
        change()
        self.pc.go.set()
        other.thread.join(WAIT)
        return other, before


@pytest.fixture
def pc():
    return Pc()


@pytest.fixture
def member(monkeypatch, pc):
    return Member(monkeypatch, pc)


@pytest.mark.parametrize("claimed_by", ["the-same-worker", "another-worker"])
@pytest.mark.parametrize("system", [False, True], ids=["user", "system"])
def test_a_launch_brings_the_end_of_the_running_job_with_its_whole_answer(member, pc, system, claimed_by):
    long = member.start("long", RUNNING, system=system)
    if claimed_by == "another-worker":
        member.executor = member.worker()
    _short, before = member.during_a_launch(long, lambda: pc.said.update({long.id: ending(long.tag, "끝".encode(), 7)}))
    long.thread.join(WAIT)
    assert pc.sent[before - 1][0] == "launch" and pc.sent[before - 1][2] == long.id
    assert len(pc.sent) == before, "the look that waited was answered, so nothing more was sent"
    result = member.results["long"]
    assert (result.termination, result.exit_code, result.output) == ("exited", 7, "끝".encode())
    short = member.results["short"]
    assert (short.termination, short.exit_code, short.output) == ("exited", 0, b"short")


def test_a_job_seen_running_is_looked_at_again_after_the_usual_pause(member, pc, monkeypatch):
    long = member.start("long", RUNNING)
    member.looked_at(long, 1)
    pauses, sleep = [], time.sleep
    monkeypatch.setattr(detached, "time", SimpleNamespace(
        monotonic=time.monotonic, sleep=lambda seconds: (pauses.append(seconds), sleep(seconds))))
    member.during_a_launch(long, pauses.clear)
    member.looked_at(long, 2)
    assert pauses and set(pauses) == {detached.POLL_INTERVAL_SECONDS}
    pc.said[long.id] = ending(long.tag)
    long.thread.join(WAIT)
    assert member.results["long"].output == b"done"


@pytest.mark.parametrize("spoil", [
    lambda reply: reply[:-12], lambda reply: reply.replace(b":end", b"!:end"),
    lambda reply: reply.partition(b"PADIEM_LOOK:")[0], lambda reply: reply.partition(b"PADIEM_LOOK:")[0] + b"PADIEM_LOOK:",
], ids=["cut", "not-base64", "missing", "only-the-word"])
def test_an_answer_that_is_not_whole_is_no_answer(member, pc, spoil):
    long = member.start("long", RUNNING)
    pc.spoil = spoil
    _short, before = member.during_a_launch(long, lambda: pc.said.update({long.id: ending(long.tag, b"all of it")}))
    long.thread.join(WAIT)
    assert pc.sent[before:] == [("look", long.id, None)] and member.results["long"].output == b"all of it"


@pytest.mark.parametrize("state", [b"missing", b"unknown", b"stopped", b"expired", b"finished"])
def test_any_other_state_is_asked_again_by_the_job_itself(member, pc, state):
    """``finished`` without the answer is an ending too large to come along."""
    long = member.start("long", RUNNING)
    asked = []

    def ends():
        pc.said[long.id] = b"PADIEM_DETACHED:" + state + b"\r\n"

    run = pc.run_command

    def then_whole(**options):
        if not options.get("deliver_as_file") and pc.go.is_set() and JOB.search(options["command"])[1] == long.id:
            asked.append(state)
            pc.said[long.id] = ending(long.tag, b"large")
        return run(**options)

    pc.run_command = then_whole
    member.during_a_launch(long, ends)
    long.thread.join(WAIT)
    assert asked == [state] and member.results["long"].output == b"large"


def test_a_stop_is_sent_whatever_a_launch_has_seen(member, pc, monkeypatch):
    monkeypatch.setattr(detached, "POLL_INTERVAL_SECONDS", 0.5)
    stop = threading.Event()
    long = member.start("long", RUNNING, cancel=stop.is_set)
    member.looked_at(long, 1)
    short = member.start("short", lambda tag: ending(tag, b"short"))
    assert pc.launching.wait(WAIT)
    stop.set()  # the job is between two looks: what it asks for next is the stop
    time.sleep(0.8)
    before, sleep = len(pc.sent), time.sleep
    monkeypatch.setattr(detached, "time", SimpleNamespace(
        monotonic=time.monotonic, sleep=lambda seconds: (pc.sent.append(("pause", None, None)), sleep(seconds))))
    pc.go.set()
    short.thread.join(WAIT)
    end = time.monotonic() + WAIT
    while len(pc.sent) == before and time.monotonic() < end:
        time.sleep(0.005)
    assert pc.sent[before] == ("stop", long.id, None)
    pc.said[long.id] = b"PADIEM_DETACHED:stopped\r\n"
    long.thread.join(WAIT)
    assert member.results["long"].termination == "cancelled"


def test_a_launch_that_is_refused_answers_nobody_and_leaves_no_watch(member, pc):
    with carried.WatchedJob("node", lambda: "look") as watched:
        script, take = carried.with_look("node", "launch")
        assert take(b'{"ok":false}') == b'{"ok":false}' and watched.answer_since(0.0) is None
        assert script.startswith("& {\nlaunch\n}\n")
        assert carried.with_look("another PC", "launch") == ("launch", None)
    assert carried.with_look("node", "launch") == ("launch", None)


def test_the_job_looked_at_longest_ago_is_carried_and_an_answer_counts_once_and_only_after_the_asking():
    with carried.WatchedJob("node", lambda: "first") as first, carried.WatchedJob(
            "node", lambda: "second") as second:
        first.looked_at, second.looked_at = 2.0, 1.0
        script, take = carried.with_look("node", "launch")
        assert "second" in script and "first" not in script
        line = MARK.search(script)[1].encode() + base64.b64encode(RUNNING)
        asked = time.monotonic()
        # The PC's console may wrap the long line.
        assert take(b"mine\r\n" + line[:60] + b"\r\n" + line[60:] + b":end\r\n") == b"mine\r\n"
        assert first.answer_since(0.0) is None
        assert second.answer_since(asked) == RUNNING and second.answer_since(asked) is None
        second.answered(RUNNING)
        assert second.answer_since(time.monotonic() + 1) is None


# -- Windows PowerShell -------------------------------------------------------------------------------

POWERSHELL = shutil.which("powershell.exe")


@pytest.mark.skipif(POWERSHELL is None, reason="requires Windows PowerShell")
@pytest.mark.parametrize("text, fits", [("한글 끝", True), ("x" * (detached.PAGE_MAX_BYTES + 1), False)], ids=["short", "large"])
def test_the_real_scripts_answer_for_both_jobs(tmp_path, monkeypatch, text, fits):
    from test_meshcentral_detached_shell import _command, _literal, _ps

    local = "[Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)"
    monkeypatch.setattr(detached, "_FILES", detached._FILES.replace(local, _literal(tmp_path)))
    monkeypatch.setattr(detached, "LAUNCH_GRACE_MS", 20000)
    jobs = ["dsp_" + secrets.token_hex(16) for _ in range(2)]
    tags = [detached.detached_envelope_tag(job, secrets.token_hex(16)) for job in jobs]
    seen = []

    def launch(at, words, code):
        script, take = carried.with_look("node", detached.detached_launch_script(
            _command(f"[Console]::OutputEncoding=[Text.Encoding]::UTF8;Write-Output '{words}'; exit {code}")
            if len(words) < 99 else f"Write-Output ('x' * {len(words)}); cmd /c exit {code}", jobs[at], envelope_tag=tags[at]))
        # Run as the file lane runs it, with the answer in its envelope.
        raw = _ps(detached._wrap(script, None, None))[2]
        seen.append(b"PADIEM_LOOK:" in raw)
        return raw if take is None else take(raw)

    first, _, transcript = launch(0, text, 7).partition(b"\n")
    assert first.strip() == FINISHED.strip() and parse_transcript(transcript, tags[0])[1] == 7
    with carried.WatchedJob("node", lambda: detached.detached_status_script(jobs[0], carried=True)) as watched:
        first, _, transcript = launch(1, "second", 3).partition(b"\n")
        answer = watched.answer_since(0.0)
    assert seen == [False, True] and first.strip() == FINISHED.strip()
    termination, code, output = parse_transcript(transcript, tags[1])
    assert (termination, code, output.strip()) == ("exited", 3, b"second")
    state, _, transcript = answer.partition(b"\n")
    assert state.strip() == FINISHED.strip()
    ended = parse_transcript(transcript, tags[0])
    assert (ended[:2] == ("exited", 7) and text.encode() in ended[2]) if fits else transcript.strip() == b""
