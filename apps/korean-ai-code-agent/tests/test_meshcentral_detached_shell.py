"""Windows process tests for the detached PC shell transport."""

from __future__ import annotations

import base64
import json
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from kagent import local_agent_meshcentral_detached as detached
from kagent.local_agent_meshcentral_command_port import (
    MeshCentralCommandOutcome,
    _file_dispatch_console_script,
    _wrap,
    parse_transcript,
)

POWERSHELL = shutil.which("powershell.exe")
requires_powershell = pytest.mark.skipif(POWERSHELL is None, reason="requires Windows PowerShell")


def _ps(script: str, *, envelope=None):
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    if len(encoded) < 24000:
        argv = [POWERSHELL, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]
        staged = None
    else:
        staged = Path(tempfile.mkdtemp()) / "stage.ps1"
        staged.write_text(script, encoding="utf-8-sig")
        argv = [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(staged)]
    try:
        reply = subprocess.run(
            argv, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=25,
        )
    finally:
        if staged is not None:
            shutil.rmtree(staged.parent, ignore_errors=True)
    return parse_transcript(reply.stdout, envelope)


def _command(text: str) -> str:
    encoded = base64.b64encode(text.encode("utf-16-le")).decode("ascii")
    return "powershell.exe -NoProfile -NonInteractive -OutputFormat Text -EncodedCommand " + encoded


def _literal(path) -> str:
    return "'" + str(path).replace("'", "''") + "'"


@pytest.fixture
def run_job(tmp_path, monkeypatch):
    local_profile = "[Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)"
    assert local_profile in detached._FILES
    monkeypatch.setattr(detached, "_FILES", detached._FILES.replace(local_profile, _literal(tmp_path)))
    release = tmp_path / "release"
    job = "dsp_" + secrets.token_hex(16)
    tag = detached.detached_envelope_tag(job, secrets.token_hex(16))
    command = _command(
        "while(-not (Test-Path -LiteralPath " + _literal(release) + ")) "
        "{ Start-Sleep -Milliseconds 50 }; Write-Output 'finished'; exit 7"
    )

    def launch(chosen=command):
        body = detached.detached_launch_script(chosen, job, envelope_tag=tag)
        control = "dsp_" + secrets.token_hex(16)
        envelope = control + ":" + secrets.token_hex(16)
        stage = _file_dispatch_console_script(body, control, None, envelope_tag=envelope)
        return _ps(stage, envelope=envelope)

    def status(*, stop=False):
        _, _, output = _ps(_wrap(detached.detached_status_script(job, stop=stop)))
        first, _, lines = output.partition(b"\n")
        return first.rstrip(b"\r"), lines

    try:
        yield launch, status, release, tag
    finally:
        release.touch()


@requires_powershell
def test_launch_returns_console_and_repeated_launch_keeps_the_first_task(run_job):
    launch, status, release, job_tag = run_job
    assert launch() == ("exited", 0, b"PADIEM_DETACHED:started\r\n")
    assert status()[0] == b"PADIEM_DETACHED:running"
    assert launch(_command("Write-Output 'duplicate'; exit 4")) == (
        "exited", 0, b"PADIEM_DETACHED:started\r\n",
    )
    for index in range(3):
        assert _ps(_wrap(_command(f"Write-Output 'short {index}'; exit 0"))) == (
            "exited", 0, f"short {index}\r\n".encode("ascii"),
        )
    assert status()[0] == b"PADIEM_DETACHED:running"
    release.touch()
    for _ in range(10):
        state, transcript = status()
        if state == b"PADIEM_DETACHED:finished":
            break
        time.sleep(0.1)
    assert state == b"PADIEM_DETACHED:finished"
    assert parse_transcript(transcript, job_tag) == ("exited", 7, b"finished\r\n")
    assert status() == (state, transcript)


class _LocalConsole:
    """This machine's console: each exchange is one PowerShell run, as the PC's console would do."""

    _host_tag = None

    def __init__(self, folder):
        self.exchanges = 0
        self.folder = folder

    def run_command(self, *, command, deliver_as_file=False, dispatch_id=None, **_options):
        self.exchanges += 1
        tag = None
        args = [POWERSHELL, "-NoProfile", "-NonInteractive"]
        if deliver_as_file:
            # Keep a second encoding off the process command line: the actual
            # command port stages a file for this exchange.
            tag = dispatch_id + ":" + secrets.token_hex(16)
            script = _file_dispatch_console_script(command, dispatch_id, None, envelope_tag=tag)
            path = self.folder / f"exchange-{self.exchanges}.ps1"
            path.write_text(script, encoding="utf-8-sig")
            args += ["-ExecutionPolicy", "Bypass", "-File", str(path)]
        else:
            encoded = base64.b64encode(command.encode("utf-16-le")).decode("ascii")
            args += ["-EncodedCommand", encoded]
        reply = subprocess.run(args, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=25)
        if tag is None:
            return MeshCentralCommandOutcome("exited", 0, reply.stdout)
        termination, code, output = parse_transcript(reply.stdout, tag)
        return MeshCentralCommandOutcome(termination, code, output)


@requires_powershell
def test_a_short_task_is_answered_in_the_launch_exchange_with_korean_output_and_exit_code(
    tmp_path, monkeypatch,
):
    local_profile = "[Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)"
    monkeypatch.setattr(detached, "_FILES", detached._FILES.replace(local_profile, _literal(tmp_path)))
    # The grace is what lets a short task finish inside the launch; a slow machine gets a wide one here.
    monkeypatch.setattr(detached, "LAUNCH_GRACE_MS", 20000)
    port = _LocalConsole(tmp_path)
    released = []
    command = _command("Write-Output '한글 출력'; exit 3")
    outcome = detached.run_detached_shell(
        port, node_ref="fixture", dispatch_id="dsp_" + secrets.token_hex(16),
        nonce=secrets.token_hex(16), command=command,
        console_lock=threading.Lock(), on_started=lambda: released.append(True) or True,
        cancel_probe=lambda: False, phase_observer=lambda _: None,
    )
    # One exchange only: the console was never handed on, so nothing else was admitted.
    assert port.exchanges == 1 and released == []
    assert (outcome.termination, outcome.exit_code) == ("exited", 3)
    assert "한글 출력".encode("utf-8") in outcome.output
    # Same bytes as the synchronous path gives for this command today.
    synchronous = parse_transcript(port.run_command(command=_wrap(command)).output, None)
    assert (outcome.termination, outcome.exit_code, outcome.output) == synchronous


def test_a_task_that_ends_inside_the_launch_exchange_is_answered_there(monkeypatch):
    dispatch = "dsp_" + "c" * 32
    nonce = "d" * 32
    tag = detached.detached_envelope_tag(dispatch, nonce)
    encoded = b"PADIEM_B64=" + tag.encode("ascii") + b":ZmluaXNoZWQ=\r\n__PADIEM_EXIT__3\r\n"
    events = []
    lock = threading.Lock()

    def exchange(**options):
        assert lock.locked() and options["timeout_seconds"] is None
        events.append("launch" if options.get("deliver_as_file") else "probe")
        return MeshCentralCommandOutcome("no_exit_code", None, b"PADIEM_DETACHED:finished\r\n" + encoded)

    def released():
        events.append("released")
        return True

    result = detached.run_detached_shell(
        SimpleNamespace(run_command=exchange), node_ref="fixture", dispatch_id=dispatch,
        nonce=nonce, command="Write-Output fixture", console_lock=lock, on_started=released,
        cancel_probe=lambda: False, phase_observer=lambda _: None,
    )
    assert events == ["launch"]
    assert (result.termination, result.exit_code, result.output) == ("exited", 3, b"finished")


def test_the_launch_waits_a_grace_so_that_a_short_task_can_answer_in_it():
    # Zero would make every launch answer "started" and a short task pay one extra exchange.
    assert detached.LAUNCH_GRACE_MS > 0


@requires_powershell
def test_stop_confirms_that_the_detached_task_ended(run_job):
    launch, status, _, _ = run_job
    assert launch() == ("exited", 0, b"PADIEM_DETACHED:started\r\n")
    assert status()[0] == b"PADIEM_DETACHED:running"
    for _ in range(5):
        stopped, transcript = status(stop=True)
        if stopped == b"PADIEM_DETACHED:stopped":
            break
    assert stopped == b"PADIEM_DETACHED:stopped" and not transcript.strip()
    assert status()[0] == b"PADIEM_DETACHED:stopped"


@requires_powershell
def test_status_distinguishes_a_missing_receipt_from_an_unreadable_one(tmp_path, monkeypatch):
    profile = "[Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)"
    monkeypatch.setattr(detached, "_FILES", detached._FILES.replace(profile, _literal(tmp_path)))
    job = "dsp_" + "f" * 32

    def status(*, stop=False):
        return _ps(_wrap(detached.detached_status_script(job, stop=stop)))[2].strip()

    assert status() == b"PADIEM_DETACHED:missing"
    job_dir = tmp_path / ("Padiem-Shell-" + job)
    job_dir.mkdir()
    (job_dir / "process.json").write_text("{broken", encoding="utf-8")
    assert status() == b"PADIEM_DETACHED:unknown"
    assert status(stop=True) == b"PADIEM_DETACHED:unknown"


def test_the_answer_names_no_work_file_path_and_keeps_the_error_text():
    job = "dsp_" + "e" * 32
    # The console wraps long lines at arbitrary places: inside the folder name, inside the
    # path, and inside the position phrase.
    raw = (
        "한글 오류\r\n"
        "powershell.exe : 오류\r\n"
        "위치 C:\\Users\\some\r\none\\AppData\\Local\\Padiem-Shell-dsp_" + "e" * 16 + "\r\n"
        + "e" * 16 + "\\worker.ps1:2 문\r\n자:1921\r\n"
        "    + CategoryInfo          : XmlException\r\n"
        "stdout at C:\\Users\\someone\\AppData\\Local\\Padiem-Shell-" + job + "\\stdout.txt\r\n"
    ).encode("utf-8")
    cleaned = detached._without_worker_location(raw, job)
    assert b"Padiem" not in cleaned, "job folder shown"
    assert b"worker" not in cleaned, "worker file shown"
    assert b"C:" not in cleaned and b"Users" not in cleaned, "PC folder shown"
    assert "위치 줄:2 문자:1921".encode("utf-8") in cleaned
    assert "한글 오류".encode("utf-8") in cleaned and b"XmlException" in cleaned
    assert cleaned.endswith("stdout at \r\n".encode("utf-8"))
    english = (
        "At C:\\Users\\someone\\AppData\\Local\\Padiem-Shell-" + job + "\\worker.ps1:5 char:9\r\n"
    ).encode("utf-8")
    assert detached._without_worker_location(english, job) == b"At line:5 char:9\r\n"



@requires_powershell
def test_a_failing_line_in_the_detached_answer_is_located_like_the_synchronous_answer(
    tmp_path, monkeypatch,
):
    local_profile = "[Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)"
    monkeypatch.setattr(detached, "_FILES", detached._FILES.replace(local_profile, _literal(tmp_path)))
    monkeypatch.setattr(detached, "LAUNCH_GRACE_MS", 20000)
    port = _LocalConsole(tmp_path)
    command = _command("Write-Output '한글 출력'; [Console]::Error.WriteLine('한글 오류'); exit 3")
    outcome = detached.run_detached_shell(
        port, node_ref="fixture", dispatch_id="dsp_" + secrets.token_hex(16),
        nonce=secrets.token_hex(16), command=command,
        console_lock=threading.Lock(), on_started=lambda: True,
        cancel_probe=lambda: False, phase_observer=lambda _: None,
    )
    synchronous = parse_transcript(port.run_command(command=_wrap(command)).output, None)
    text = outcome.output
    # No path of the PC's work files, and no sign of them in the answer.
    assert b"Padiem-Shell" not in text, "job folder name shown"
    assert b"worker.ps1" not in text, "worker file shown"
    assert str(tmp_path).encode() not in text, "PC folder shown"
    # The Korean output and the error record keep their content, as the synchronous answer does.
    assert "한글 출력".encode("utf-8") in text and b"powershell.exe : " in text
    assert (outcome.termination, outcome.exit_code) == (synchronous[0], synchronous[1]) == ("exited", 3)
    # Both locate the failing line in the same form: line and column, no file.
    location = re.compile("위치 줄:\\d+ 문자:\\d+|At line:\\d+ char:\\d+".encode("utf-8"))
    assert location.search(text) and location.search(synchronous[2])


@requires_powershell
def test_stop_ends_the_worker_process_itself(run_job, tmp_path):
    launch, status, _, _ = run_job
    assert launch() == ("exited", 0, b"PADIEM_DETACHED:started\r\n")
    record = json.loads(next(tmp_path.glob("Padiem-Shell-*/process.json")).read_text(encoding="utf-8"))
    assert _ps(f"if(Get-Process -Id {int(record['pid'])} -ErrorAction SilentlyContinue){{'alive'}}else{{'gone'}}")[2].strip() == b"alive"
    for _ in range(5):
        stopped, _ = status(stop=True)
        if stopped == b"PADIEM_DETACHED:stopped":
            break
    assert stopped == b"PADIEM_DETACHED:stopped"
    assert _ps(f"if(Get-Process -Id {int(record['pid'])} -ErrorAction SilentlyContinue){{'alive'}}else{{'gone'}}")[2].strip() == b"gone"


def test_monitor_recovers_a_lost_launch_reply_using_the_same_job(monkeypatch):
    monkeypatch.setattr(detached, "time", SimpleNamespace(monotonic=lambda: 0, sleep=lambda _: None))
    dispatch = "dsp_" + "a" * 32
    nonce = "b" * 32
    tag = detached.detached_envelope_tag(dispatch, nonce)
    encoded = b"PADIEM_B64=" + tag.encode("ascii") + b":ZmluaXNoZWQ=\r\n__PADIEM_EXIT__7\r\n"
    events = []
    replies = iter((
        MeshCentralCommandOutcome("no_reply", None, b""),
        MeshCentralCommandOutcome("no_exit_code", None, b"PADIEM_DETACHED:running\r\n"),
        MeshCentralCommandOutcome("no_exit_code", None, b"PADIEM_DETACHED:finished\r\n" + encoded),
    ))
    lock = threading.Lock()

    def exchange(**options):
        assert lock.locked()
        if options.get("deliver_as_file"):
            assert options["timeout_seconds"] is None
        else:
            assert options["timeout_seconds"] == detached.STATUS_EXCHANGE_TIMEOUT_SECONDS
            assert options["reap_idle_on_timeout"] is False
        events.append("launch" if options.get("deliver_as_file") else "probe")
        return next(replies)

    def confirmed():
        assert not lock.locked()
        events.append("released")
        return True

    result = detached.run_detached_shell(
        SimpleNamespace(run_command=exchange), node_ref="fixture", dispatch_id=dispatch,
        nonce=nonce, command="Write-Output fixture", console_lock=lock, on_started=confirmed,
        cancel_probe=lambda: False, phase_observer=lambda _: None,
    )
    assert events == ["launch", "probe", "released", "probe"]
    assert (result.termination, result.exit_code, result.output) == ("exited", 7, b"finished")



@requires_powershell
def test_page_script_hands_over_the_start_of_a_helper_reply_and_only_then(run_job):
    launch, status, release, tag = run_job
    reply = ('{"request_id":"req_x","status":"ok","exit_code":0,"stdout_b64":"MQ0KMg0K","stderr_b64":""}')
    cmd = _command(
        "Write-Output '" + reply + "'; "
        "while(-not (Test-Path -LiteralPath " + _literal(release) + ")) { Start-Sleep -Milliseconds 50 }"
    )
    assert launch(cmd) == ("exited", 0, b"PADIEM_DETACHED:started\r\n")
    folder = next(release.parent.glob("Padiem-Shell-*"))
    job = folder.name.removeprefix("Padiem-Shell-")
    held = (folder / "partial.bin")
    for _ in range(25):
        if held.exists() and held.stat().st_size >= len(reply):
            break
        time.sleep(0.1)
    size = held.stat().st_size
    _, _, raw = _ps(_wrap(detached.detached_output_page_script(job, 5, 4)))
    row = next(line for line in raw.splitlines() if line.startswith(b"PADIEM_DETACHED_ENVELOPE:"))
    declared, encoded = row.split(b":", 2)[1:]
    assert int(declared) == size and base64.b64decode(encoded) == held.read_bytes()
    _, _, plain = _ps(_wrap(detached.detached_output_page_script(job, 5, 4, probe=False)))
    part, total = detached.parse_detached_output_page(plain, 5)
    assert part == held.read_bytes()[5:9] and total == size
    release.touch()


@requires_powershell
def test_running_detached_worker_exposes_utf8_by_byte_cursor(run_job):
    launch, status, release, tag = run_job
    first = "\uD55C\uAE00"
    cmd = _command(
        "Write-Output '" + first + "'; "
        "while(-not (Test-Path -LiteralPath " + _literal(release) + ")) "
        "{ Start-Sleep -Milliseconds 50 }; Write-Output 'tail'; exit 7"
    )
    assert launch(cmd) == ("exited", 0, b"PADIEM_DETACHED:started\r\n")
    folder = next(release.parent.glob("Padiem-Shell-*"))
    job = folder.name.removeprefix("Padiem-Shell-")
    early = first.encode("utf-8") + b"\r\n"
    for _ in range(25):
        _, _, raw = _ps(_wrap(detached.detached_output_page_script(job, 0, 4)))
        part, committed = detached.parse_detached_output_page(raw, 0)
        if committed >= len(early):
            break
        time.sleep(0.1)
    assert committed >= len(early)
    chunks = [part]
    offset = len(part)
    while offset < committed:
        _, _, raw = _ps(_wrap(detached.detached_output_page_script(job, offset, 4)))
        part, total = detached.parse_detached_output_page(raw, offset)
        assert total >= committed and part
        chunks.append(part)
        offset += len(part)
    assert b"".join(chunks) == early
    assert (folder / "partial.bin").read_bytes() == early
    release.touch()
    for _ in range(20):
        state, transcript = status()
        if state == b"PADIEM_DETACHED:finished":
            break
        time.sleep(0.1)
    assert state == b"PADIEM_DETACHED:finished"
    assert parse_transcript(transcript, tag) == ("exited", 7, early + b"tail\r\n")


def test_byte_cursor_rejects_gaps_and_corrupt_base64():
    prefix = b"PADIEM_DETACHED_PART:"
    assert detached.parse_detached_output_page(prefix + b"2:5:YQ==", 2) == (b"a", 5)
    for frame, wanted in (
        (prefix + b"2:5:YQ==", 1),
        (prefix + b"2:2:YQ==", 2),
        (prefix + b"2:5:???", 2),
        (b"PADIEM_DETACHED_PART_GAP", 2),
    ):
        with pytest.raises(ValueError):
            detached.parse_detached_output_page(frame, wanted)


@pytest.mark.parametrize("request_stop", [False, True])
def test_unanswered_exchanges_release_the_console_and_end_without_relaunch(monkeypatch, request_stop):
    lock = threading.Lock()
    acknowledged = []
    launch_seen = threading.Event()
    status_entered = threading.Event()
    permit_timeout = threading.Event()
    beside_it = threading.Event()
    now = 1_000
    deadline = now + 5 * 60

    def exchange(*, timeout_seconds, command, **options):
        nonlocal deadline, now
        assert lock.locked()
        if options.get("deliver_as_file"):
            assert timeout_seconds is None
            assert not launch_seen.is_set(), "the shell may only be launched once"
            launch_seen.set()
            return MeshCentralCommandOutcome("no_exit_code", None, b"PADIEM_DETACHED:started\r\n")
        assert timeout_seconds == 12
        assert options["reap_idle_on_timeout"] is False
        assert ("taskkill.exe" in command) is request_stop
        assert now < deadline, "the monitor polled after five minutes without a valid reply"
        if not status_entered.is_set():
            status_entered.set()
            assert permit_timeout.wait(2), "test did not allow the simulated exchange to finish"
            if not request_stop:
                now += timeout_seconds - 1
                deadline = now + 5 * 60
                return MeshCentralCommandOutcome("no_exit_code", None, b"PADIEM_DETACHED:running\r\n")
        if not request_stop and now + timeout_seconds >= deadline:
            now = deadline
            return MeshCentralCommandOutcome("no_exit_code", None, b"PADIEM_DETACHED:unknown\r\n")
        now += timeout_seconds
        return MeshCentralCommandOutcome("timed_out", None, b"")

    def next_command():
        if status_entered.wait(3):
            permit_timeout.set()
            if lock.acquire(timeout=3):
                try:
                    beside_it.set()
                finally:
                    lock.release()

    def between_polls(seconds):
        nonlocal now
        assert beside_it.wait(3), "the next PC command must take the console before polling again"
        now += seconds

    monkeypatch.setattr(detached, "time", SimpleNamespace(monotonic=lambda: now, sleep=between_polls))
    next_thread = threading.Thread(target=next_command, daemon=True)
    next_thread.start()
    try:
        result = detached.run_detached_shell(
            SimpleNamespace(run_command=exchange), node_ref="fixture", dispatch_id="dsp_" + "a" * 32,
            nonce="b" * 32, command="Write-Output fixture", console_lock=lock,
            on_started=lambda: acknowledged.append(True) or True,
            cancel_probe=lambda: launch_seen.is_set() and request_stop, phase_observer=lambda _: None,
        )
        assert result == MeshCentralCommandOutcome("no_reply", None, b"")
        assert deadline <= now < deadline + 12
        assert acknowledged == [True]
        assert not lock.locked()
    finally:
        permit_timeout.set()
        next_thread.join(timeout=4)


def test_running_restarts_the_five_minute_window_and_a_final_reply_is_delivered(monkeypatch):
    now = 1_000

    def sleep(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr(detached, "time", SimpleNamespace(monotonic=lambda: now, sleep=sleep))
    dispatch, nonce = "dsp_" + "a" * 32, "b" * 32
    tag = detached.detached_envelope_tag(dispatch, nonce)
    envelope = b"PADIEM_B64=" + tag.encode("ascii") + b":ZmluaXNoZWQ=\r\n__PADIEM_EXIT__7\r\n"
    miss = MeshCentralCommandOutcome("timed_out", None, b"")
    replies = iter((
        MeshCentralCommandOutcome("no_exit_code", None, b"PADIEM_DETACHED:started\r\n"),
        *([miss] * 20),
        MeshCentralCommandOutcome("no_exit_code", None, b"PADIEM_DETACHED:running\r\n"),
        *([miss] * 20),
        MeshCentralCommandOutcome("no_exit_code", None, b"PADIEM_DETACHED:finished\r\n" + envelope),
    ))

    def exchange(*, timeout_seconds, **_):
        nonlocal now
        reply = next(replies)
        if reply is miss:
            now += timeout_seconds
        return reply

    outcome = detached.run_detached_shell(
        SimpleNamespace(run_command=exchange), node_ref="fixture",
        dispatch_id=dispatch, nonce=nonce, command="Write-Output fixture", console_lock=threading.Lock(),
        on_started=lambda: True, cancel_probe=lambda: False, phase_observer=lambda _: None,
    )
    assert now - 1_000 > 5 * 60
    assert (outcome.termination, outcome.exit_code, outcome.output) == ("exited", 7, b"finished")
