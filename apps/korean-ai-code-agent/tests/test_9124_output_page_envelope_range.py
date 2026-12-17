"""#9124: a running helper job's page is read from the asked range of its reply, at any size.

The PC helper's reply holds the job's output as the Base64 value of stdout_b64. The executor used to read
the whole reply through, sixteen exchanges at most (about 1 MB), and a larger reply answered "no bytes yet"
until the job ended. Now the page script finds the value on the PC and hands over only the characters of the
asked range, with the reply around the value: a page is one exchange at any size, in the coordinates of the
finished output. A value still being written answers the whole groups of four characters already written.

The stub PC answers the script it is given, the old one on main as well, so the same tests show the old
limit. The PowerShell test runs the real page script and holds it to the line the stub answers.
"""
from __future__ import annotations

import base64
from contextlib import nullcontext
import json
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

from kagent import local_agent_meshcentral_detached as detached
from kagent import local_agent_output_page_envelope as envelope_module
from kagent.local_agent_meshcentral_command_port import (
    MeshCentralCommandOutcome, _file_dispatch_console_script, parse_transcript,
)
from kagent.local_agent_output_page import output_page_outcome
from kagent.local_agent_user_helper_outcome import parse_user_helper_outcome
from padiem_ai_core.pc_detached_page import PAGE_MAX_BYTES, page_text, parse_detached_output_page

JOB = "dsp_" + "f" * 32
#: 2,430,000 bytes of output, about 3.2 MB of reply: far past the old sixteen exchanges.
OUTPUT = b"".join(("%07d 한글 출력 줄\r\n" % n).encode("utf-8") for n in range(90_000))
KEY = b'"stdout_b64":"'


def envelope(output=OUTPUT, stderr=b"", **fields):
    reply = {"request_id": "req_" + "b" * 32, "status": "ok", "exit_code": 0,
             "stdout_b64": base64.b64encode(output).decode("ascii"),
             "stderr_b64": base64.b64encode(stderr).decode("ascii"),
             "truncated": False, "error_code": None, "duration_ms": 31000}
    reply.update(fields)
    return json.dumps(reply, separators=(",", ":")).encode("ascii") + b"\r\n"


class _Pc:
    """The PC's page script, answered from the bytes the job folder holds; every reply is kept."""

    def __init__(self, held):
        self.held, self.replies = held, []

    def run_command(self, **options):
        script = options["command"]
        pos = int(re.search(r"\$pos=(\d+)", script)[1])
        cap = int(re.search(r"\$cap=(\d+)", script)[1])
        found = re.search(r"\[int64\](\d+),\$total", script)
        whole = int(found[1]) if found else 0
        line = None
        if "PADIEM_DETACHED_ENVELOPE" not in script:
            # A page of the file itself: what the old executor read the whole reply through with.
            line = b"PADIEM_DETACHED_PART:%d:%d:" % (pos, len(self.held)) + base64.b64encode(self.held[pos:pos + cap])
        elif "PADIEM_DETACHED_ENVELOPE_RANGE" in script and len(self.held) > whole:
            line = envelope_module.envelope_range_line(self.held, pos, cap)
        if line is None:
            line = b"PADIEM_DETACHED_ENVELOPE:%d:" % len(self.held) + base64.b64encode(self.held[:whole])
        self.replies.append(line)
        return MeshCentralCommandOutcome("exited", 0, line)


class _Executor:
    def __init__(self, port):
        self._command_port = port

    def _console_lock(self, node_ref):
        return nullcontext()


class _Dispatch:
    node_ref = "node//pc"

    def __init__(self, offset, length, job=JOB):
        self.output_page = {"job_id": job, "offset": offset, "length": length}


def page(held, offset, length=PAGE_MAX_BYTES):
    """(page bytes, committed bytes, the PC's replies) for one page of a running job."""
    pc = _Pc(held)
    outcome = output_page_outcome(_Executor(pc), _Dispatch(offset, length))
    assert outcome.termination == "exited"
    data, committed = parse_detached_output_page(outcome.body, offset)
    return data, committed, pc.replies


def test_the_reply_is_far_past_the_old_sixteen_exchanges():
    held = envelope()
    assert len(OUTPUT) > 2 * 1024 * 1024 and len(held) > 3 * 16 * PAGE_MAX_BYTES
    assert parse_user_helper_outcome(held).body == OUTPUT


@pytest.mark.parametrize("offset", [len(OUTPUT) // 2 + 1, len(OUTPUT) - PAGE_MAX_BYTES, len(OUTPUT) - 1000])
def test_a_page_of_a_large_running_reply_is_the_finished_bytes_in_one_exchange(offset):
    held = envelope()
    finished = parse_user_helper_outcome(held).body
    data, committed, replies = page(held, offset)
    assert data == finished[offset:offset + PAGE_MAX_BYTES] and committed == len(finished)
    # One exchange, carrying the asked range rather than the reply.
    assert len(replies) == 1 and len(replies[0]) < 2 * PAGE_MAX_BYTES


def test_reading_on_from_the_middle_continues_into_the_finished_output():
    held = envelope()
    finished = parse_user_helper_outcome(held).body
    offset = len(finished) // 2 + 1  # inside a Korean character
    joined, start = b"", None
    for _ in range(3):
        data, committed, _ = page(held, offset, 40_000)
        text, first, following = page_text(data, offset)
        assert committed == len(finished) and (start is None or first == offset)
        start = first if start is None else start
        joined += text.encode("utf-8")
        offset = following
    # The job ends; the server now serves the same coordinates from the finished output.
    assert joined + finished[offset:] == finished[start:]


def test_the_end_of_a_large_reply_answers_like_the_finished_output():
    held = envelope()
    assert page(held, len(OUTPUT))[:2] == (b"", len(OUTPUT))
    beyond = output_page_outcome(_Executor(_Pc(held)), _Dispatch(len(OUTPUT) + 1, 10))
    assert beyond.body == b"PADIEM_DETACHED_PART_GAP"


def test_a_page_across_the_end_of_stdout_goes_on_into_stderr_as_the_finished_output_does():
    stderr = "경고: 마지막 줄\r\n".encode("utf-8") * 50
    held = envelope(stderr=stderr)
    finished = parse_user_helper_outcome(held).body
    assert finished == OUTPUT + stderr
    for offset, length in ((len(OUTPUT) - 500, 2000), (len(OUTPUT) + 100, 300)):
        data, committed, replies = page(held, offset, length)
        assert data == finished[offset:offset + length] and committed == len(finished)
        assert len(replies) == 1


def test_a_value_still_being_written_answers_only_its_whole_groups_of_four():
    held = envelope()
    value = held.index(KEY) + len(KEY)
    cut = held[:value + 1_000_003]  # 250,000 groups of four, and three characters of the next
    data, committed, _ = page(cut, 700_000, 60_000)
    assert data == OUTPUT[700_000:750_000] and committed == 750_000
    assert page(cut, 750_000)[:2] == (b"", 750_000)
    assert page(cut, 800_000)[:2] == (b"", 800_000)  # nothing there yet


def test_a_closed_value_whose_reply_is_still_being_written_answers_stdout_only():
    held = envelope()
    cut = held[:held.index(b'"', held.index(KEY) + len(KEY)) + 5]
    data, committed, _ = page(cut, len(OUTPUT) - 10, 100)
    assert data == OUTPUT[-10:] and committed == len(OUTPUT)
    assert page(cut, len(OUTPUT) + 1, 100)[:2] == (b"", len(OUTPUT) + 1)


def test_a_large_reply_that_is_not_ok_answers_what_the_finished_parse_gives():
    held = envelope(status="error", error_code="user_helper_timeout")
    finished = parse_user_helper_outcome(held).body
    assert finished.startswith(b'{"ok": false')
    data, committed, _ = page(held, 0)
    assert data == finished and committed == len(finished)


POWERSHELL = shutil.which("powershell.exe")
requires_powershell = pytest.mark.skipif(POWERSHELL is None, reason="requires Windows PowerShell")


def _powershell(script: str) -> bytes:
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    if len(encoded) < 24000:
        argv = [POWERSHELL, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]
        staged = None
    else:
        staged = Path(tempfile.mkdtemp()) / "stage.ps1"
        staged.write_text(script, encoding="utf-8-sig")
        argv = [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(staged)]
    try:
        completed = subprocess.run(
            argv, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=60,
        )
    finally:
        if staged is not None:
            shutil.rmtree(staged.parent, ignore_errors=True)
    return completed.stdout


class _LocalConsole:
    """This machine's console: each exchange is one PowerShell run of the page script, as on the PC."""

    def __init__(self):
        self.replies = []

    def run_command(self, *, command, **_options):
        self.replies.append(_powershell(command))
        return MeshCentralCommandOutcome("exited", 0, self.replies[-1])


def _running_page(job, offset, length):
    """(page bytes, committed bytes) through the executor's own page path, and the console's replies."""
    console = _LocalConsole()
    outcome = output_page_outcome(_Executor(console), _Dispatch(offset, length, job))
    assert outcome.termination == "exited"
    return parse_detached_output_page(outcome.body, offset), console.replies


def _range_row(reply: bytes) -> bytes:
    return next(line for line in reply.splitlines() if line.startswith(envelope_module.RANGE_PREFIX))


def _literal(path) -> str:
    return "'" + str(path).replace("'", "''") + "'"


#: The helper client's way of writing its reply, with the output OUTPUT holds.
_HELPER_REPLY = r"""
$text=[Text.StringBuilder]::new()
for($n=0; $n -lt 90000; $n++){ [void]$text.Append($n.ToString('D7')).Append(' 한글 출력 줄').Append("`r`n") }
$reply=[ordered]@{
  request_id='req_' + ('c' * 32); status='ok'; exit_code=0;
  stdout_b64=[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($text.ToString()));
  stderr_b64=''; truncated=$false; error_code=$null; duration_ms=31000
}
Write-Output ($reply | ConvertTo-Json -Compress)
while(-not (Test-Path -LiteralPath @@RELEASE@@)) { Start-Sleep -Milliseconds 50 }
"""


@requires_powershell
def test_windows_powershell_pages_a_large_running_helper_reply_by_range(tmp_path, monkeypatch):
    local_profile = "[Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)"
    monkeypatch.setattr(detached, "_FILES", detached._FILES.replace(local_profile, _literal(tmp_path)))
    release = tmp_path / "release"
    job = "dsp_" + secrets.token_hex(16)
    command = "powershell.exe -NoProfile -NonInteractive -OutputFormat Text -EncodedCommand " + base64.b64encode(
        _HELPER_REPLY.replace("@@RELEASE@@", _literal(release)).encode("utf-16-le")).decode("ascii")
    body = detached.detached_launch_script(
        command, job, envelope_tag=detached.detached_envelope_tag(job, secrets.token_hex(16)))
    control = "dsp_" + secrets.token_hex(16)
    tag = control + ":" + secrets.token_hex(16)
    try:
        launched = _powershell(_file_dispatch_console_script(body, control, None, envelope_tag=tag))
        assert parse_transcript(launched, tag) == ("exited", 0, b"PADIEM_DETACHED:started\r\n")
        held_path = tmp_path / ("Padiem-Shell-" + job) / "partial.bin"
        deadline = time.monotonic() + 60
        while not (held_path.exists() and held_path.read_bytes().endswith(b"}\r\n")):
            assert time.monotonic() < deadline, "the helper reply was not written"
            time.sleep(0.2)
        held = held_path.read_bytes()
        finished = parse_user_helper_outcome(held).body
        assert finished == OUTPUT and len(held) > 3 * 16 * PAGE_MAX_BYTES

        for offset in (len(OUTPUT) // 2 + 1, len(OUTPUT) - 1000):
            (data, committed), replies = _running_page(job, offset, PAGE_MAX_BYTES)
            assert data == finished[offset:offset + PAGE_MAX_BYTES] and committed == len(finished)
            # One exchange; the real script's line is the one the stub PC above answers.
            assert len(replies) == 1
            assert _range_row(replies[0]) == envelope_module.envelope_range_line(held, offset, PAGE_MAX_BYTES)

        # The same reply while its value is still being written, as another job folder holds it.
        writing = "dsp_" + secrets.token_hex(16)
        cut = held[:held.index(KEY) + len(KEY) + 1_000_003]
        (tmp_path / ("Padiem-Shell-" + writing)).mkdir()
        (tmp_path / ("Padiem-Shell-" + writing) / "partial.bin").write_bytes(cut)
        page_of_cut, replies = _running_page(writing, 700_000, 60_000)
        assert page_of_cut == (OUTPUT[700_000:750_000], 750_000)
        assert _range_row(replies[0]) == envelope_module.envelope_range_line(cut, 700_000, 60_000)
    finally:
        release.touch()
