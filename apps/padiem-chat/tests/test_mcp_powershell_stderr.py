"""Windows subprocess checks for both production shell capture paths."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.mcp_gateway_shell import build_pc_shell_command
from app.mcp_gateway_transport import _is_tool_error


REPO = Path(__file__).resolve().parents[3]
POWERSHELL = shutil.which("powershell.exe")
pytestmark = pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell is required")


@pytest.fixture
def execution_modules(monkeypatch):
    monkeypatch.syspath_prepend(str(REPO / "apps/korean-ai-code-agent/src"))
    monkeypatch.syspath_prepend(str(REPO / "apps/claw-connect"))
    from claw_connect import user_session_helper
    from kagent import local_agent_meshcentral_command_port, local_agent_result_payload
    from kagent.local_agent_oracle_mesh_executor import OracleMeshExecutionOutcome
    from kagent.local_agent_shell_streams import read_system_shell_streams
    from kagent.local_agent_user_helper_outcome import parse_user_helper_outcome

    return SimpleNamespace(
        helper=user_session_helper, wrap=local_agent_meshcentral_command_port._wrap,
        result=local_agent_result_payload.result_payload, outcome=OracleMeshExecutionOutcome,
        unpack=read_system_shell_streams, user_outcome=parse_user_helper_outcome,
    )


def _windows_call(argv, *, cwd=None):
    return subprocess.run(argv, cwd=cwd, capture_output=True, timeout=35,
                          creationflags=subprocess.CREATE_NO_WINDOW)


def _ps_call(script, *, cwd=None):
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return _windows_call([POWERSHELL, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded], cwd=cwd)


def _system_frame(modules, command, cwd, *, shell="powershell"):
    wrapped = build_pc_shell_command({"command": command, "cwd": str(cwd), "shell": shell})
    result = _ps_call(modules.wrap(wrapped))
    frame = re.search(rb"(?m)^PADIEM_B64=([A-Za-z0-9+/=]*)\r?$", result.stdout)
    code = re.search(rb"(?m)^__PADIEM_EXIT__(-?\d+)\r?$", result.stdout)
    assert frame is not None and code is not None
    payload = base64.b64decode(frame[1], validate=True)
    assert modules.unpack(payload) is not None
    return wrapped, modules.outcome(termination="exited", exit_code=int(code[1]), body=payload)


def _user_frame(modules, command, cwd, *, shell="powershell"):
    request = SimpleNamespace(shell=shell, command=command)
    process = _windows_call(modules.helper.build_argv(request), cwd=cwd)
    reply = {
        "status": "ok", "exit_code": process.returncode,
        "stdout_b64": base64.b64encode(process.stdout).decode("ascii"),
        "stderr_b64": base64.b64encode(process.stderr).decode("ascii"),
    }
    return modules.user_outcome(json.dumps(reply).encode("ascii"))


def _test_command(case, fixture_dir):
    missing = fixture_dir / "missing_pc_output_fixture"
    if case in {"rg", "mixed"} and not shutil.which("rg.exe"):
        pytest.skip("ripgrep is required for this case")
    if case == "git" and not shutil.which("git.exe"):
        pytest.skip("Git is required for this case")
    quoted = "'" + str(missing).replace("'", "''") + "'"
    if case == "rg":
        return f"rg abc {quoted}", ("rg:", "missing_pc_output_fixture"), 2
    if case == "git":
        return f"git -C {quoted} status", ("fatal:", "missing_pc_output_fixture"), 128
    if case == "write-error":
        return "Write-Error ('fixture-'+'ps-error'); exit 13", ("fixture-ps-error", "WriteErrorException"), 13
    if case == "native-no-newline":
        return (
            "[Console]::Error.Write('native-before-error'); Write-Error ('fixture-'+'ps-error'); exit 7",
            ("native-before-error", "fixture-ps-error", "WriteErrorException"), 7,
        )
    if case == "korean":
        return "[Console]::Error.WriteLine('\ud55c\uae00 \uc624\ub958'); exit 23", ("\ud55c\uae00 \uc624\ub958",), 23
    return (
        f"Write-Output 'stdout-fixture'; Write-Error ('fixture-'+'ps-error'); rg abc {quoted}",
        ("stdout-fixture", "fixture-ps-error", "rg:", "missing_pc_output_fixture"), 2,
    )


@pytest.mark.parametrize("mode", ["system", "user"])
@pytest.mark.parametrize("case", ["rg", "git", "write-error", "korean", "mixed", "native-no-newline"])
def test_native_and_powershell_stderr_keeps_output_and_verified_exit(execution_modules, tmp_path, mode, case):
    modules = execution_modules
    command, markers, exit_code = _test_command(case, tmp_path)
    if mode == "system":
        dispatched, outcome = _system_frame(modules, command, tmp_path)
    else:
        dispatched, outcome = None, _user_frame(modules, command, tmp_path)
    dispatch = SimpleNamespace(kind="command", command_text=dispatched, dispatch_id="dispatch-fixture",
                               nonce="nonce-fixture", node_ref="node-fixture")
    result = modules.result(dispatch, outcome)
    assert result["exit_code"] == exit_code and result["termination"] == "exited"
    output = result["content_utf8"]
    assert all(marker in output for marker in markers)
    assert "#< CLIXML" not in output and "ProcessStreamReader_CliXmlError" not in output
    assert not _is_tool_error({"status": "failed", "termination": result["termination"],
                               "exit_code": result["exit_code"], "output": output})


def test_system_frame_preserves_both_raw_streams(execution_modules, tmp_path):
    modules = execution_modules
    command = (
        "$o=[byte[]](@(65)*90000 + @(10,0,255)); "
        "[Console]::OpenStandardOutput().Write($o,0,$o.Length); "
        "$e=[byte[]](@(66)*90000 + @(13,10,128)); "
        "[Console]::OpenStandardError().Write($e,0,$e.Length); exit 7"
    )
    _, result = _system_frame(modules, command, tmp_path)
    assert result.exit_code == 7
    assert modules.unpack(result.body) == (b"A" * 90_000 + b"\n\0\xff", b"B" * 90_000 + b"\r\n\x80")



@pytest.mark.parametrize("mode", ["system", "user"])
def test_korean_cp949_listing_utf16_line_and_ps_error_mix(execution_modules, tmp_path, mode):
    """One real command: CP949 Korean, a Korean file name, UTF-16LE and a CLIXML error.

    The captured bytes still hold the CP949 text and the #< CLIXML marker; the
    submitted text is readable Korean with no tag noise, and its digest is over
    that text.
    """
    modules = execution_modules
    name = "한글-파일.txt"
    (tmp_path / name).write_text("fixture", encoding="utf-8")
    narrow = "한글-CP949"
    (tmp_path / "cp949.txt").write_bytes((narrow + "\r\n").encode("cp949"))
    wide = "WSL-배포판"
    command = (
        "cmd.exe /d /s /c type cp949.txt; "
        f"cmd.exe /d /s /c dir /b {name}; "
        f"cmd.exe /d /u /s /c echo {wide}; "
        "Write-Error ('한글-'+'오류'); exit 5"
    )
    if mode == "system":
        dispatched, outcome = _system_frame(modules, command, tmp_path)
        stdout, stderr = modules.unpack(outcome.body)
        assert (narrow + "\r\n").encode("cp949") in stdout
        assert (wide + "\r\n").encode("utf-16-le") in stdout
        assert b"#< CLIXML" in stderr
    else:
        dispatched, outcome = None, _user_frame(modules, command, tmp_path)
    dispatch = SimpleNamespace(kind="command", command_text=dispatched,
                               dispatch_id="dispatch-fixture", nonce="nonce-fixture",
                               node_ref="node-fixture")
    result = modules.result(dispatch, outcome)
    output = result["content_utf8"]
    assert (result["termination"], result["exit_code"]) == ("exited", 5)
    assert name in output and narrow in output and wide in output and "한글-오류" in output
    assert "#< CLIXML" not in output and "<Objs" not in output
    assert result["content_sha256"] == hashlib.sha256(output.encode("utf-8")).hexdigest()
    assert result["content_bytes"] == len(output.encode("utf-8"))


@pytest.mark.parametrize("mode", ["system", "user"])
@pytest.mark.parametrize("shell", ["powershell", "cmd"])
def test_native_processes_preserve_mixed_windows_output(execution_modules, tmp_path, mode, shell):
    modules = execution_modules
    narrow = "after-\ud55c\uae00\r\n"
    wide = "WSL-\ubc30\ud3ec\ud310\r\n"
    (tmp_path / "narrow.bin").write_bytes(narrow.encode("cp949"))
    expected = narrow.encode("cp949") + wide.encode("utf-16-le")

    # Native TYPE writes the file bytes. A second cmd.exe /u emits UTF-16LE
    # as WSL does without requiring a WSL distribution on the CI runner.
    wide_command = "cmd.exe /d /u /s /c echo " + wide.rstrip("\r\n")
    if shell == "powershell":
        command = "cmd.exe /d /s /c type narrow.bin; " + wide_command
    else:
        command = "type narrow.bin & " + wide_command

    if mode == "system":
        dispatched, outcome = _system_frame(modules, command, tmp_path, shell=shell)
        assert modules.unpack(outcome.body) == (expected, b"")
    else:
        dispatched, outcome = None, _user_frame(modules, command, tmp_path, shell=shell)
        assert outcome.body == expected

    dispatch = SimpleNamespace(kind="command", command_text=dispatched, dispatch_id="dispatch-fixture",
                               nonce="nonce-fixture", node_ref="node-fixture")
    result = modules.result(dispatch, outcome)
    assert (result["termination"], result["exit_code"]) == ("exited", 0)
    assert result["content_utf8"] == narrow + wide
    assert result["output_encoding"] == "mixed"
    assert "output_encoding_lossy" not in result
    assert result["content_sha256"] == hashlib.sha256((narrow + wide).encode("utf-8")).hexdigest()


def test_running_system_page_is_the_same_utf8_prefix_as_the_mixed_final_output(execution_modules, tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    import time

    from kagent import local_agent_meshcentral_detached as detached
    from kagent.local_agent_meshcentral_command_port import _file_dispatch_console_script, parse_transcript
    from kagent.local_agent_meshcentral_system_shell import SystemShellLease
    from padiem_ai_core.pc_detached_page import parse_detached_output_page

    modules = execution_modules
    release = tmp_path / "complete"
    profile = "[Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)"
    monkeypatch.setattr(detached, "_FILES", detached._FILES.replace(profile, "'" + str(tmp_path).replace("'", "''") + "'"))
    command = (
        "Write-Output '한글 진행'; while(-not (Test-Path -LiteralPath 'complete'))"
        "{Start-Sleep -Milliseconds 50}; "
        "[Console]::OutputEncoding=[Text.Encoding]::GetEncoding(949); "
        "[Console]::WriteLine('한글 CP949'); [Console]::OutputEncoding=[Text.Encoding]::UTF8; "
        "Write-Error '한글 오류'; exit 29"
    )
    script = build_pc_shell_command({"command": command, "cwd": str(tmp_path)}, capture_progress=True)
    job = SimpleNamespace(
        kind="command", command_text=script, dispatch_id="dsp_" + "b" * 32,
        nonce="2" * 32, node_ref="node//fixture", device_id="node//fixture", owner_ref="owner-fixture",
    )
    expiry = datetime.now(timezone.utc) + timedelta(minutes=1)
    lease = SystemShellLease(job, lambda _: (200, {"claimed_until": expiry.isoformat()}), interval=20, retry=5)
    assert lease.refresh()
    tag = detached.detached_envelope_tag(job.dispatch_id, job.nonce)

    def run_pc(name, ps, tag=None):
        path = tmp_path / (name + ".ps1")
        path.write_text(ps, encoding="utf-8-sig")
        reply = _windows_call([POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                               "-File", str(path)], cwd=tmp_path)
        return parse_transcript(reply.stdout, tag)

    carrier = "dsp_" + "c" * 32
    carrier_tag = carrier + ":" + "3" * 32
    launch = detached.detached_launch_script(script, job.dispatch_id, envelope_tag=tag, system_lease=lease)
    initial = _file_dispatch_console_script(launch, carrier, None, envelope_tag=carrier_tag)
    assert run_pc("launch", initial, carrier_tag)[2].startswith(b"PADIEM_DETACHED:")
    try:
        live = tmp_path / ("Padiem-Shell-" + job.dispatch_id) / "running.bin"
        until = time.monotonic() + detached.STATUS_EXCHANGE_TIMEOUT_SECONDS
        while not (live.exists() and live.stat().st_size):
            assert time.monotonic() < until, "stdout did not appear while the system shell was running"
            time.sleep(0.05)
        page = detached.detached_output_page_script(job.dispatch_id, 0)
        observed = run_pc("page", modules.wrap(page))[2]
        prefix, committed = parse_detached_output_page(observed, 0)
        assert prefix == "한글 진행\r\n".encode() and committed == len(prefix)
        assert not release.exists()
    finally:
        release.touch()

    probe = modules.wrap(detached.detached_status_script(job.dispatch_id, system_lease=lease))
    until = time.monotonic() + detached.STATUS_EXCHANGE_TIMEOUT_SECONDS
    while True:
        state, _, frame = run_pc("probe", probe)[2].partition(b"\n")
        if state.rstrip(b"\r") == b"PADIEM_DETACHED:finished":
            break
        assert time.monotonic() < until
    termination, code, body = parse_transcript(frame, tag)
    output = modules.result(job, modules.outcome(termination=termination, exit_code=code, body=body))
    stdout, stderr = modules.unpack(body)
    assert "한글 CP949".encode("cp949") in stdout and stderr
    assert output["termination"] == "exited" and output["exit_code"] == 29
    assert output["content_utf8"].encode().startswith(prefix)
    assert "한글 CP949" in output["content_utf8"] and "한글 오류" in output["content_utf8"]
    assert "#< CLIXML" not in output["content_utf8"]
