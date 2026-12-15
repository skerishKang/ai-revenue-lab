"""Exercise the real port's Windows wrapper with a harmless local command."""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest
from padiem_ai_core.pc_browser_dispatch import BROWSER_COMMAND_PREFIX

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from kagent import local_agent_meshcentral_command_port as port
from kagent import local_agent_meshcentral_staged_command as staged
from kagent.local_agent_meshcentral_dispatch_job import job_name
from kagent.local_agent_oracle_mesh_executor import OracleMeshExecutor


WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell and Job Objects")
BROWSER_REF = "pc_browser:browser_open:fixture"
REFUSAL = {"ok": False, "code": "browser_job_unavailable"}


def _quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def _powershell(script, temp):
    executable = shutil.which("powershell.exe")
    assert executable, "Windows PowerShell is required on the Windows test leg"
    # A temporary file avoids the Windows command-line and console echo differences;
    # the flags and the reply parser still come from the real command port.
    path = temp / "transport.ps1"
    path.write_text(script, encoding="utf-8-sig")
    completed = subprocess.run(
        [executable, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(path)],
        env={**os.environ, "TEMP": str(temp), "TMP": str(temp)},
        capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    assert completed.returncode == 0, completed.stderr.decode(errors="replace")
    assert completed.stderr == b""
    return completed


def _through_queue(tmp_path, command, dispatch_id, *, ref=None, before_run=None):
    def run(argv, **_):
        script = argv[argv.index("--run") + 1]
        if before_run is not None:
            before_run(script)
        return _powershell(script, tmp_path)

    node = "node/fixture/pc"
    command_port = port.MeshCentralCliCommandPort(
        meshctrl_js="unused.js", url="wss://example.invalid", login_user="fixture",
        password_provider=lambda: "fixture", command_runner=run,
    )
    payload = {"dispatch_id": dispatch_id, "nonce": "fixture", "node_ref": node,
               "file_path": "command", "command_id": "fixture", "run_id": "run-fixture",
               "kind": "command", "command_text": command, "tool_request_ref": ref}
    executor = OracleMeshExecutor(
        chat_origin="https://example.invalid", channel_secret="fixture-only" * 2,
        read_port=SimpleNamespace(read_bytes=lambda **_: pytest.fail("unexpected read")),
        command_port=command_port, transport=lambda *_: (200, {"ok": True, "dispatch": payload}),
    )
    dispatch = executor.poll_once()
    assert dispatch is not None
    return executor.execute(dispatch)


def _fixture_command(marker):
    code = "from pathlib import Path; import sys, time; time.sleep(.05); Path(sys.argv[1]).touch(); print('child-ran')"
    return "& " + _quote(sys.executable) + " -c " + _quote(code) + " " + _quote(marker)


def _browser_command(body):
    # The reviewed builder prefix, without any code that uses the installed helper.
    return BROWSER_COMMAND_PREFIX + "'e30='));" + body


@WINDOWS
@pytest.mark.parametrize("ref, browser_script, refused", [
    pytest.param(BROWSER_REF, True, True, id="browser"),
    pytest.param(BROWSER_REF, False, False, id="ordinary-file-with-browser-ref"),
    pytest.param(None, True, False, id="browser-script-without-ref"),
    pytest.param("fixture:pc_browser:browser_open", True, False, id="non-prefix-ref"),
])
def test_queue_refuses_only_browser_when_job_setup_fails(tmp_path, monkeypatch, ref, browser_script, refused):
    monkeypatch.setattr(port, "dispatch_job_create_ps", lambda _: "$__padiem_job=[IntPtr]::Zero;")
    marker = tmp_path / "child-ran"
    command = _fixture_command(marker)
    if browser_script:
        command = _browser_command(command)
    outcome = _through_queue(tmp_path, command, "dsp_" + uuid4().hex, ref=ref)

    assert outcome.termination == "exited"
    if refused:
        assert not marker.exists(), "browser body ran without a Job"
        assert outcome.exit_code == 1
        assert json.loads(outcome.body) == REFUSAL
    else:
        assert marker.exists()
        assert outcome.exit_code == 0
        assert outcome.body.strip() == b"child-ran"


@WINDOWS
@pytest.mark.parametrize("delivery", ["queue", "terminal", "file"])
def test_browser_child_inherits_the_actual_named_job(tmp_path, delivery):
    dispatch = "dsp_" + uuid4().hex
    driver = tmp_path / "member.py"
    driver.write_text(
        "import ctypes as c, sys, time\n"
        "from ctypes import wintypes as w\n"
        "k = c.WinDLL('kernel32', use_last_error=True)\n"
        "k.OpenJobObjectW.argtypes = w.DWORD, w.BOOL, w.LPCWSTR\n"
        "k.OpenJobObjectW.restype = w.HANDLE\n"
        "k.GetCurrentProcess.restype = w.HANDLE\n"
        "k.IsProcessInJob.argtypes = w.HANDLE, w.HANDLE, c.POINTER(w.BOOL)\n"
        "k.CloseHandle.argtypes = (w.HANDLE,)\n"
        "job = k.OpenJobObjectW(4, False, sys.argv[1])\n"
        "assert job, c.get_last_error()\n"
        "try:\n"
        "    inside = w.BOOL()\n"
        "    assert k.IsProcessInJob(k.GetCurrentProcess(), job, c.byref(inside)), c.get_last_error()\n"
        "    assert inside.value\n"
        "    time.sleep(.05)\n"
        "    print('child-in-dispatch-job')\n"
        "finally:\n"
        "    k.CloseHandle(job)\n",
        encoding="ascii",
    )
    command = _browser_command("& " + " ".join(map(_quote, (sys.executable, driver, job_name(dispatch)))))
    if delivery == "queue":
        outcome = _through_queue(tmp_path, command, dispatch, ref=BROWSER_REF)
        reply = outcome.termination, outcome.exit_code, outcome.body
    else:
        reply = _wrapped_reply(delivery, command, dispatch, tmp_path)
    assert (*reply[:2], reply[2].strip()) == ("exited", 0, b"child-in-dispatch-job")


def _wrapped_reply(delivery, command, dispatch, tmp_path):
    tag = dispatch + ":" + "a" * 16
    if delivery == "file":
        script = port._file_dispatch_console_script(command, dispatch, None, envelope_tag=tag,
                                                    browser_job_required=True)
    else:
        script = port._wrap(command, dispatch, split_markers=True, envelope_tag=tag,
                            browser_job_required=True)
    return port.parse_transcript(_powershell(script, tmp_path).stdout, tag)


@WINDOWS
@pytest.mark.parametrize("delivery", ["terminal", "file"])
def test_job_setup_failure_cannot_start_a_child_in_other_console_paths(tmp_path, monkeypatch, delivery):
    monkeypatch.setattr(port, "dispatch_job_create_ps", lambda _: "$__padiem_job=[IntPtr]::Zero;")
    marker = tmp_path / "child-ran"
    dispatch = "dsp_" + uuid4().hex
    termination, exit_code, output = _wrapped_reply(delivery, _browser_command(_fixture_command(marker)),
                                                    dispatch, tmp_path)
    assert not marker.exists()
    assert (termination, exit_code, json.loads(output)) == ("exited", 1, REFUSAL)


@WINDOWS
@pytest.mark.parametrize("job_fails", [True, False], ids=["refused", "completed"])
def test_oversize_browser_dispatch_removes_the_uploaded_command(tmp_path, monkeypatch, job_fails):
    marker = tmp_path / "child-ran"
    limit = 4096
    command = _browser_command("$null='" + "x" * limit + "'; " + _fixture_command(marker))
    monkeypatch.setattr(port, "_MAX_ARGV_ELEMENT_BYTES", limit)
    monkeypatch.setattr(staged, "STAGE_PIECE_CHARS", 2048)
    if job_fails:
        monkeypatch.setattr(port, "dispatch_job_create_ps", lambda _: "$__padiem_job=[IntPtr]::Zero;")
    uploaded = []
    cleanup_rounds = []

    def before_run(script):
        if "[scriptblock]::Create([Text.Encoding]::UTF8.GetString($b))" in script:
            paths = list(tmp_path.glob("padiem-stage-*.b64"))
            assert len(paths) == 1
            assert paths[0].read_bytes() == base64.b64encode(command.encode("utf-8"))
            uploaded.extend(paths)
        if "PADIEM_STAGE_OK:removed" in script:
            cleanup_rounds.append(script)

    outcome = _through_queue(tmp_path, command, "dsp_" + uuid4().hex, ref=BROWSER_REF, before_run=before_run)

    assert len(uploaded) == 1, "the loader never received the staged command"
    assert not uploaded[0].exists(), "the staged upload was left on disk"
    if job_fails:
        assert not marker.exists()
        assert (outcome.termination, outcome.exit_code, json.loads(outcome.body)) == ("exited", 1, REFUSAL)
        assert len(cleanup_rounds) == 1
    else:
        assert marker.exists()
        assert (outcome.termination, outcome.exit_code, outcome.body.strip()) == ("exited", 0, b"child-ran")
        assert not cleanup_rounds
