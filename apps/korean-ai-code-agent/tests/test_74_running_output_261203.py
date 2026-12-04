"""Ops issue 74: the output of a running PC job is readable while it runs.

Measured in production on 12-03 (a command printing 80 KB lines for about 40 s): pc_shell_read answered
0 bytes with committed_bytes 0 for about 48 s, then the whole 3,200,391 bytes at once, still "running".
The range reads themselves (#9376) were right. What was missing is output that exists while the job runs.

The path: the PC helper (resident on the PC) already sends the child's stdout as chunk frames while it
runs. The job's worker runs the executor's PowerShell pipe client, which used to keep every chunk in
memory and print ONE JSON reply after the last frame; the worker pipes the client's output into
partial.bin, so partial.bin stayed empty until the job ended. The page script that serves
pc_shell_read reads that file. Now the client also spools the stdout bytes to running.bin in the
job folder as they arrive (when it runs in a job folder), and the page script serves running.bin
while it exists: raw bytes, the same coordinates as the finished output.

Windows PowerShell tests run only where it exists; the end-to-end test runs the real helper pipe, the
real client and the real worker. No imports from other test files.
"""
from __future__ import annotations

import base64
import json
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
for _path in (ROOT / "apps" / "claw-connect", ROOT / "apps" / "korean-ai-code-agent" / "src",
              ROOT / "packages" / "padiem-ai-core", ROOT / "packages" / "padiem-control-plane"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from kagent import local_agent_meshcentral_detached as detached  # noqa: E402
from kagent.local_agent_helper_attachment import USER_HELPER_PIPE_CLIENT_PS  # noqa: E402
from kagent.local_agent_meshcentral_command_port import (  # noqa: E402
    _file_dispatch_console_script,
    _wrap,
    parse_transcript,
)
from kagent.local_agent_oracle_mesh_executor import OracleMeshExecutor  # noqa: E402

POWERSHELL = shutil.which("powershell.exe")
requires_powershell = pytest.mark.skipif(
    POWERSHELL is None or sys.platform != "win32", reason="requires Windows PowerShell")
LOCAL_PROFILE = "[Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)"


def _ps(script: str, *, envelope=None):
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    if len(encoded) < 24000:
        argv = [POWERSHELL, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]
        staged = None
    else:
        # A staged client outgrows the command line; the PC console delivers it as a file, and so does this.
        staged = Path(tempfile.mkdtemp()) / "stage.ps1"
        staged.write_text(script, encoding="utf-8-sig")
        argv = [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(staged)]
    try:
        reply = subprocess.run(argv, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=60)
    finally:
        if staged is not None:
            shutil.rmtree(staged.parent, ignore_errors=True)
    return parse_transcript(reply.stdout, envelope)


def _literal(path) -> str:
    return "'" + str(path).replace("'", "''") + "'"


def _page(job: str, offset: int, length: int = 65536):
    """One page exchange on this machine: (part, committed) as the executor reads it."""
    _, _, raw = _ps(_wrap(detached.detached_output_page_script(job, offset, length)))
    return detached.parse_detached_output_page(raw, offset)


@pytest.fixture
def job_folder(tmp_path, monkeypatch):
    assert LOCAL_PROFILE in detached._FILES
    monkeypatch.setattr(detached, "_FILES", detached._FILES.replace(LOCAL_PROFILE, _literal(tmp_path)))
    job = "dsp_" + secrets.token_hex(16)
    folder = tmp_path / ("Padiem-Shell-" + job)
    folder.mkdir()
    return job, folder


@requires_powershell
def test_the_page_script_serves_the_spool_while_the_reply_file_is_still_empty(job_folder):
    job, folder = job_folder
    (folder / "partial.bin").write_bytes(b"")
    (folder / "running.bin").write_bytes(b"line1\r\nline2\r\n")
    part, committed = _page(job, 0)
    assert (part, committed) == (b"line1\r\nline2\r\n", 14)
    part, committed = _page(job, 7, 4)
    assert (part, committed) == (b"line", 14)


@requires_powershell
def test_the_committed_count_follows_the_spool_as_it_grows(job_folder):
    job, folder = job_folder
    (folder / "partial.bin").write_bytes(b"")
    spool = folder / "running.bin"
    spool.write_bytes(b"abcdef")
    assert _page(job, 0)[1] == 6
    with spool.open("ab") as stream:
        stream.write(b"ghij")
    assert _page(job, 6) == (b"ghij", 10)


@requires_powershell
def test_the_spool_is_raw_output_even_when_it_looks_like_a_helper_reply(job_folder):
    job, folder = job_folder
    text = b'{"request_id":"req_x","status":"ok","stdout_b64":"AAAA"}\r\n'
    (folder / "partial.bin").write_bytes(b"")
    (folder / "running.bin").write_bytes(text)
    _, _, raw = _ps(_wrap(detached.detached_output_page_script(job, 0, 65536)))
    assert b"PADIEM_DETACHED_ENVELOPE" not in raw
    assert detached.parse_detached_output_page(raw, 0) == (text, len(text))


@requires_powershell
def test_without_a_spool_the_reply_file_is_read_as_before(job_folder):
    job, folder = job_folder
    reply = '{"request_id":"req_x","status":"ok","exit_code":0,"stdout_b64":"MQ0KMg0K","stderr_b64":""}'
    (folder / "partial.bin").write_text(reply, encoding="ascii")
    _, _, raw = _ps(_wrap(detached.detached_output_page_script(job, 0, 4)))
    assert b"PADIEM_DETACHED_ENVELOPE:" in raw


def test_the_client_spools_stdout_only_inside_a_job_folder_and_keeps_its_reply():
    # The reply is still built from the accumulated chunks, as before.
    assert "$stdout.AddRange" in USER_HELPER_PIPE_CLIENT_PS
    assert "[Convert]::ToBase64String($stdout.ToArray())" in USER_HELPER_PIPE_CLIENT_PS
    # The spool is written next to the job's partial.bin and only when that file is there.
    assert "'running.bin'" in USER_HELPER_PIPE_CLIENT_PS
    assert "[IO.File]::Exists((Join-Path $PSScriptRoot 'partial.bin'))" in USER_HELPER_PIPE_CLIENT_PS
    # A failing spool never touches the command: it is switched off, not retried.
    assert "$__spoolOff" in USER_HELPER_PIPE_CLIENT_PS


def test_the_page_script_prefers_the_spool_and_skips_the_reply_probe_for_it():
    script = detached.detached_output_page_script("dsp_" + "a" * 32, 0, 4)
    assert "'running.bin'" in script
    assert script.index("running.bin") < script.index("Seek($pos,'Begin')")
    assert "if(-not $raw){" in script


@pytest.fixture
def real_lane(tmp_path, monkeypatch):
    """The real helper pipe server, a sandboxed ProgramData and a job base folder in tmp_path."""
    from claw_connect import user_helper_service as service

    secret = b"deployment-secret-for-the-74-running-output"
    device = "dev_" + uuid.uuid4().hex
    programdata = tmp_path / "ProgramData"
    (programdata / "Padiem").mkdir(parents=True)
    secret_file = programdata / "Padiem" / "user-helper.secret"
    secret_file.write_bytes(secret + b"\n")
    monkeypatch.setenv("PROGRAMDATA", str(programdata))
    base = tmp_path / "local"
    base.mkdir()
    monkeypatch.setattr(detached, "_FILES", detached._FILES.replace(LOCAL_PROFILE, _literal(base)))
    listener = service.WindowsPipeListener(device)
    failures: list[BaseException] = []

    def serve() -> None:
        try:
            service.serve_pipe(device_id=device, secret=secret, listener=listener, max_requests=1,
                               peer_verifier=lambda connection: None)
        except BaseException as exc:  # noqa: BLE001 - asserted by the test
            failures.append(exc)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    yield base, device, secret_file, failures
    thread.join(timeout=60)


def _client_script(*, command: str, device: str, secret_file: Path) -> str:
    script = OracleMeshExecutor.build_user_helper_pipe_client_ps(
        request_id="req_" + "7" * 32, shell="powershell", command=command, cwd=None,
        timeout_seconds=120, distro=None,
        task_arguments='--device-id "%s" --secret-file "%s"' % (device, secret_file),
        emit_transport_heartbeat=False,
    )
    # The OS-boundary identity checks need privileges a test process lacks (as in the #7105 round trip).
    stubs = ("\nfunction __PadiemConsoleIdentity(){ return @(0,'S-1-5-TEST-STUB') }"
             "\nfunction __PadiemPipeServerOk($c,$s,$u){ return $true }")
    return script.replace("\ntry {", stubs + "\ntry {", 1)


SMALL = ("1..5 | ForEach-Object { Write-Output ('line' + $_); Start-Sleep -Milliseconds 1500 }",
         b"line1", b"line5", None)
# The production case in small: long lines (80 KB, so a frame cuts a line) printed over a few seconds.
LARGE = ("1..12 | ForEach-Object { Write-Output (('L{0:00}' -f $_) + ('x' * 81917)); Start-Sleep -Milliseconds 700 }",
         b"L01", b"L12", 12 * 81922)


@requires_powershell
@pytest.mark.parametrize("case", [SMALL, LARGE], ids=["short_lines", "80kb_lines"])
def test_a_running_helper_job_shows_its_output_before_it_ends(real_lane, case):
    child, first_mark, last_mark, whole = case
    base, device, secret_file, failures = real_lane
    job = "dsp_" + secrets.token_hex(16)
    tag = detached.detached_envelope_tag(job, secrets.token_hex(16))
    client = _client_script(command=child, device=device, secret_file=secret_file)
    body = detached.detached_launch_script(client, job, envelope_tag=tag)
    control = "dsp_" + secrets.token_hex(16)
    envelope = control + ":" + secrets.token_hex(16)
    assert _ps(_file_dispatch_console_script(body, control, None, envelope_tag=envelope),
               envelope=envelope) == ("exited", 0, b"PADIEM_DETACHED:started\r\n")
    folder = base / ("Padiem-Shell-" + job)
    spool = folder / "running.bin"

    # The first lines are on the PC while the job is still running.
    mid = b""
    for _ in range(150):
        mid = spool.read_bytes() if spool.exists() else b""
        if mid:
            break
        time.sleep(0.2)
    assert mid.startswith(first_mark), "no output reached the job folder while the job ran"
    assert last_mark not in mid
    _, _, state = _ps(_wrap(detached.detached_status_script(job)))
    assert state.startswith(b"PADIEM_DETACHED:running"), state
    # pc_shell_read's page script answers from it, and the reply file has nothing yet.
    part, committed = _page(job, 0)
    # The page is read after the first sample while the spool keeps growing (an 80 KB line arrives in frames,
    # so the first sample can hold only the front of the first line). The page is raw spool bytes: it must be
    # a prefix of the spool as it is after the page was read, which only ever grows.
    later = spool.read_bytes()
    assert part and committed >= len(part) and later.startswith(part)
    assert (folder / "partial.bin").stat().st_size == 0

    # When the job has ended the finished output is the same bytes.
    final = b""
    for _ in range(120):
        _, _, state = _ps(_wrap(detached.detached_status_script(job)))
        first, _, transcript = state.partition(b"\n")
        if first.startswith(b"PADIEM_DETACHED:finished"):
            final = transcript
            break
        time.sleep(0.5)
    assert final, "the job never finished"
    _, _, reply_text = parse_transcript(final, tag)
    reply = json.loads(reply_text.decode("utf-8"))
    assert reply["status"] == "ok" and reply["exit_code"] == 0
    stdout = base64.b64decode(reply["stdout_b64"])
    assert stdout.startswith(first_mark) and last_mark in stdout
    assert whole is None or len(stdout) == whole
    assert spool.read_bytes() == stdout
    assert failures == []
