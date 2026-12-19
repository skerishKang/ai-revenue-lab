"""#105: the verified windowed helper must use explicit, bounded pipes."""
from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from uuid import uuid4

import pytest

from app.claw_pc_browser_command import pc_browser_command
from app import claw_pc_browser_helper
from padiem_ai_core.pc_browser_dispatch import BROWSER_COMMAND_PREFIX


_INSTALL = "Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'Padiem'"
_HELPER = "padiem-user-helper.exe"
_COPY = os.environ.get("PADIEM_TEST_BROWSER_HELPER_COPY")
_WINDOWS = pytest.mark.skipif(
    os.name != "nt" or not ctypes.windll.shell32.IsUserAnAdmin(),
    reason="requires Windows PowerShell and elevation for the Administrators-owned fixture ACL",
)


def _command():
    return pc_browser_command("browser_open", arguments={"url": "https://example.com/"})


def test_verified_launch_redirects_both_pipes_and_keeps_the_job_prefix():
    command = _command()
    assert command.startswith(BROWSER_COMMAND_PREFIX)
    assert "\n" not in command and "\r" not in command
    assert "$req | & $helperPath" not in command
    assert "Diagnostics.Process" in command
    assert ".UseShellExecute=$false" in command
    assert ".RedirectStandardInput=$true" in command
    assert ".RedirectStandardOutput=$true" in command
    assert ".RedirectStandardError=$true" in command
    assert ".ReadToEndAsync()" in command and ".WaitForExit(" in command
    assert command.index("Get-FileHash -InputStream $helperPin") < command.index("--pc-browser-child")
    assert command.index("AssignProcessToJobObject($browserJob,$browserBroker.Handle)") < command.index(
        '$requestBytes=[Text.Encoding]::UTF8.GetBytes("PADIEM-PC-BROWSER-START'
    )


def _manifest(folder, exe, *, capability=True, good_hash=True):
    parser = folder / "padiem-document-parser.exe"
    parser.write_bytes(b"existence fixture; never executed")
    digest = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
    helper_hash = digest(exe) if good_hash else "a" * 64
    doc = {"schema": 1, "version": "0.3.0-rc9", "artifacts": [
        {"filename": exe.name, "sha256": helper_hash, "size_bytes": exe.stat().st_size},
        {"filename": parser.name, "sha256": digest(parser), "size_bytes": parser.stat().st_size},
    ]}
    if capability:
        doc["capabilities"] = ["pc-browser-child"]
    manifest = folder / "pc-helper-manifest.json"
    manifest.write_text(json.dumps(doc), encoding="ascii")
    (folder / "helper-status.json").write_text(json.dumps({
        "version": doc["version"], "release_manifest_sha256": digest(manifest),
        "sha256": helper_hash, "parser_sha256": digest(parser),
    }), encoding="ascii")
    secured = _run(folder, """
$ErrorActionPreference='Stop'
$root=$env:BR105_TEST_BUNDLE
$folderAcl=[Security.AccessControl.DirectorySecurity]::new()
$folderAcl.SetSecurityDescriptorSddlForm('O:BAG:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)')
Set-Acl -LiteralPath $root -AclObject $folderAcl
foreach($name in @('padiem-user-helper.exe','padiem-document-parser.exe','pc-helper-manifest.json','helper-status.json')){
    $fileAcl=[Security.AccessControl.FileSecurity]::new()
    $fileAcl.SetSecurityDescriptorSddlForm('O:BAG:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)')
    Set-Acl -LiteralPath (Join-Path $root $name) -AclObject $fileAcl
}
""")
    assert secured.returncode == 0, secured.stderr.decode(errors="replace")


def _shell():
    return Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"


def _run(tmp_path, script, *, extra_env=None):
    ps1 = tmp_path / "run.ps1"
    ps1.write_text(script, encoding="utf-8-sig")
    env = {**os.environ, "BR105_TEST_BUNDLE": str(tmp_path), "TEMP": str(tmp_path), "TMP": str(tmp_path),
           **(extra_env or {})}
    return subprocess.run(
        [str(_shell()), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(ps1)],
        cwd=tmp_path, env=env, capture_output=True, timeout=65, creationflags=subprocess.CREATE_NO_WINDOW,
    )


def _fixture_command(request, *, append_exit=True):
    command = _command()
    assert command.count(_INSTALL) == 1
    assert command.startswith(BROWSER_COMMAND_PREFIX)
    first_request_end = command.index("));", len(BROWSER_COMMAND_PREFIX))
    encoded = base64.b64encode(request).decode("ascii")
    command = BROWSER_COMMAND_PREFIX + "'" + encoded + "'" + command[first_request_end:]
    command = command.replace(_INSTALL, "$env:BR105_TEST_BUNDLE")
    return command + "\nexit $LASTEXITCODE" if append_exit else command


def _staged_browser_command(folder, command, *, extra_env=None):
    from kagent.local_agent_meshcentral_command_port import MeshCentralCliCommandPort

    rounds = []

    def local_console(argv, **_):
        text = argv[argv.index("--run") + 1]
        rounds.append(text)
        assert max(map(len, text.encode("utf-8").splitlines())) < 8191
        done = subprocess.run(
            [str(_shell()), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", "-"],
            input=text.encode("utf-8") + b"\r\nexit\r\n", capture_output=True, timeout=35,
            env={**os.environ, "BR105_TEST_BUNDLE": str(folder), "TEMP": str(folder), "TMP": str(folder),
                 **(extra_env or {})},
            cwd=folder, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        assert done.stderr == b"", done.stderr.decode(errors="replace")
        return done

    port = MeshCentralCliCommandPort(
        meshctrl_js="fixture.js", url="wss://example.invalid", login_user="fixture",
        password_provider=lambda: "fixture", command_runner=local_console,
    )
    outcome = port.run_command(node_ref="node/fixture/pc", command=command, dispatch_id="dsp_" + uuid4().hex,
                               browser_job_required=True, stage_oversize=True)
    assert len(rounds) > 1, "long browser dispatch did not use the verified staging rounds"
    assert all("-File $__fp" not in text for text in rounds)
    assert "ComputeHash($b)" in rounds[-1] and "[scriptblock]::Create" in rounds[-1]
    scopes = {name for text in rounds for name in re.findall(r"\\(padiem-stage-[a-f0-9]{32})'", text)}
    assert len(scopes) == 1
    assert not (Path(os.environ["LOCALAPPDATA"]) / scopes.pop()).exists()
    assert not list(folder.glob("padiem-stage-*.b64"))
    return outcome


@_WINDOWS
@pytest.mark.parametrize("capability,good_hash", [(False, True), (True, False)])
def test_present_but_untrusted_helper_is_not_replaced_with_ambient_python(tmp_path, capability, good_hash):
    exe = tmp_path / _HELPER
    exe.write_bytes(b"must not execute")
    _manifest(tmp_path, exe, capability=capability, good_hash=good_hash)
    response = _run(tmp_path, _fixture_command(b"{}"), extra_env={"PATH": ""})
    assert response.stderr == b""
    assert response.returncode == 1
    assert json.loads(response.stdout) == {"ok": "false", "code": "browser_child_bundle_invalid"}


@_WINDOWS
@pytest.mark.skipif(not _COPY, reason="optional local run with an explicitly supplied helper copy")
@pytest.mark.parametrize("request_bytes", [b"", b"{}"])
def test_gui_helper_copy_reads_to_eof_and_returns_its_own_answer(tmp_path, request_bytes):
    assert _COPY is not None
    copy = Path(_COPY).resolve(strict=True)
    assert not copy.is_relative_to(Path(os.environ["ProgramData"]).resolve())
    exe = tmp_path / _HELPER
    shutil.copyfile(copy, exe)
    _manifest(tmp_path, exe)
    response = _staged_browser_command(tmp_path, _fixture_command(request_bytes, append_exit=False))
    assert (response.termination, response.exit_code) == ("exited", 1)
    answer = json.loads(response.output)
    assert answer["code"] == "browser_action_unsupported"
    assert answer["request_id"]


def _build_helper_fixture(folder):
    source = Path(__file__).parent / "fixtures" / "pc_browser_windowed_helper.cs"
    shutil.copyfile(source, folder / "fixture.cs")
    done = _run(folder, "Add-Type -Path (Join-Path $env:BR105_TEST_BUNDLE 'fixture.cs') "
                "-OutputAssembly (Join-Path $env:BR105_TEST_BUNDLE 'padiem-user-helper.exe') "
                "-OutputType WindowsApplication -ErrorAction Stop")
    assert done.returncode == 0, done.stderr.decode(errors="replace")
    return folder / _HELPER


@_WINDOWS
@pytest.mark.parametrize("staged_console", [False, True], ids=["direct", "staged-console"])
def test_helper_reply_is_collected_while_a_full_stderr_pipe_is_drained(tmp_path, staged_console):
    _manifest(tmp_path, _build_helper_fixture(tmp_path))
    request = {"ok": "true", "text": "한글"}
    if staged_console:
        command = _fixture_command(json.dumps(request, ensure_ascii=False).encode("utf-8"), append_exit=False)
        response = _staged_browser_command(tmp_path, command, extra_env={"BR105_TEST_MODE": "reply"})
        assert (response.termination, response.exit_code, json.loads(response.output)) == ("exited", 0, request)
        return
    command = _fixture_command(json.dumps(request, ensure_ascii=False).encode("utf-8"))
    response = _run(tmp_path, "[Console]::OutputEncoding=[Text.Encoding]::UTF8;" + command,
                    extra_env={"BR105_TEST_MODE": "reply"})
    assert response.stderr == b""
    assert response.returncode == 0
    assert json.loads(response.stdout) == request


@_WINDOWS
def test_verified_helper_that_exits_silently_does_not_use_the_missing_helper_fallback(tmp_path):
    _manifest(tmp_path, _build_helper_fixture(tmp_path))
    response = _run(tmp_path, _fixture_command(b"{}"), extra_env={"PATH": "", "BR105_TEST_MODE": "empty"})
    assert response.stderr == b""
    assert response.returncode == 1
    assert json.loads(response.stdout) == {"ok": "false", "code": "browser_child_no_answer"}


@_WINDOWS
def test_stdin_bytes_are_exact_even_when_console_input_encoding_uses_a_bom(tmp_path):
    _manifest(tmp_path, _build_helper_fixture(tmp_path))
    marker = tmp_path / "stdin.bin"
    payload = '{"text":"한글"}'.encode("utf-8")
    response = _run(tmp_path, "[Console]::InputEncoding=[Text.Encoding]::UTF8;" + _fixture_command(payload),
                    extra_env={"BR105_TEST_MODE": "raw", "BR105_TEST_PIDS": str(marker)})
    assert response.stderr == b""
    assert response.returncode == 0
    assert marker.read_bytes() == payload


@_WINDOWS
def test_verified_helper_start_failure_has_its_own_code(tmp_path):
    exe = tmp_path / _HELPER
    exe.write_bytes(b"not a PE")
    _manifest(tmp_path, exe)
    response = _run(tmp_path, _fixture_command(b"{}"), extra_env={"PATH": ""})
    assert response.stderr == b""
    assert response.returncode == 1
    assert json.loads(response.stdout) == {"ok": "false", "code": "browser_child_execution_failed"}


@_WINDOWS
def test_broker_io_failure_does_not_append_json_to_partial_helper_stdout(tmp_path, monkeypatch):
    _manifest(tmp_path, _build_helper_fixture(tmp_path))
    source = claw_pc_browser_helper.BROKER_SOURCE
    drained = "[Threading.Tasks.Task]::WaitAll([Threading.Tasks.Task[]]@($stdout,$stderr))"
    assert source.count(drained) == 1
    monkeypatch.setattr(claw_pc_browser_helper, "BROKER_SOURCE",
                        source.replace(drained, drained + ";throw 'fixture_drain_failure'"))
    response = _run(tmp_path, _fixture_command(b'{"ok":"true"}'), extra_env={"BR105_TEST_MODE": "reply"})
    assert response.returncode == 1 and response.stderr == b""
    assert json.loads(response.stdout) == {"ok": "false", "code": "browser_child_execution_failed"}


@_WINDOWS
def test_timeout_if_broker_does_not_read_parent_pipe(tmp_path, monkeypatch):
    _manifest(tmp_path, _build_helper_fixture(tmp_path))
    broker_progress = tmp_path / "broker-started.txt"
    helper_progress = tmp_path / "started-pids.txt"
    source = claw_pc_browser_helper.BROKER_SOURCE
    read = "$reader=[IO.StreamReader]::new([Console]::OpenStandardInput(),$utf8,$true)"
    assert source.count(read) == 1
    stalled = "[IO.File]::WriteAllText($env:BR105_TEST_BROKER,'read blocked');Start-Sleep -Seconds 20;"
    monkeypatch.setattr(claw_pc_browser_helper, "BROKER_SOURCE", source.replace(read, stalled + read))
    monkeypatch.setattr(claw_pc_browser_helper, "BROWSER_HELPER_TIMEOUT_MS", 3000)
    start = time.monotonic()
    response = _run(tmp_path, _fixture_command(b"x" * 131072), extra_env={
        "BR105_TEST_BROKER": str(broker_progress), "BR105_TEST_PIDS": str(helper_progress),
    })
    assert response.stderr == b"" and response.returncode == 1
    assert json.loads(response.stdout) == {"ok": "false", "code": "browser_child_timeout"}
    assert time.monotonic() - start < 12
    assert broker_progress.exists() and not helper_progress.exists()


def _live_fixture_pids(pid_file, exe):
    """Verify identities using the same native handle used for emergency cleanup."""
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    api.OpenProcess.restype = wintypes.HANDLE
    api.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
    )
    api.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    api.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    api.CloseHandle.argtypes = (wintypes.HANDLE,)
    live = []
    if not pid_file.exists():
        return live
    for value in pid_file.read_text(encoding="ascii").split():
        pid = int(value)
        handle = api.OpenProcess(0x101001, False, pid)  # synchronize, query limited, terminate
        if not handle:
            assert ctypes.get_last_error() == 87, f"cannot verify fixture PID {pid}"
            continue
        try:
            buffer = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buffer))
            if (api.WaitForSingleObject(handle, 0) == 258
                    and api.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size))
                    and Path(buffer.value) == exe):
                live.append(pid)
                # A failing assertion must not leave the fixture behind.
                assert api.TerminateProcess(handle, 1)
                assert api.WaitForSingleObject(handle, 3000) == 0
        finally:
            api.CloseHandle(handle)
    return live


@_WINDOWS
def test_success_keeps_a_detached_process_available_for_later_browser_steps(tmp_path):
    from kagent.local_agent_meshcentral_command_port import _wrap, parse_transcript

    exe = _build_helper_fixture(tmp_path)
    marker = tmp_path / "started-pids.txt"
    _manifest(tmp_path, exe)
    dispatch = "dsp_" + uuid4().hex
    tag = dispatch + ":" + uuid4().hex
    script = _wrap(_fixture_command(b"{}", append_exit=False), dispatch,
                   envelope_tag=tag, browser_job_required=True)
    live = []
    try:
        response = _run(tmp_path, script, extra_env={"BR105_TEST_PIDS": str(marker), "BR105_TEST_MODE": "persist"})
        assert response.stderr == b""
        assert response.returncode == 0
        termination, code, body = parse_transcript(response.stdout, tag)
        assert (termination, code, json.loads(body)) == ("exited", 0, {"ok": "true"})
    finally:
        live = _live_fixture_pids(marker, exe)
    _, leaf_pid = map(int, marker.read_text(encoding="ascii").split())
    assert live == [leaf_pid]


@_WINDOWS
def test_no_helper_starts_without_inner_job_assignment(tmp_path):
    exe = _build_helper_fixture(tmp_path)
    _manifest(tmp_path, exe)
    marker = tmp_path / "started-pids.txt"
    script = _fixture_command(b"{}")
    assignment = "[PadiemBrowser105.Lifetime]::AssignProcessToJobObject($browserJob,$browserBroker.Handle)"
    assert script.count(assignment) == 1
    try:
        response = _run(tmp_path, script.replace(assignment, "$false"), extra_env={"BR105_TEST_PIDS": str(marker)})
        assert response.stderr == b""
        assert response.returncode == 1
        assert json.loads(response.stdout) == {"ok": "false", "code": "browser_job_unavailable"}
        assert not marker.exists()
    finally:
        assert _live_fixture_pids(marker, exe) == []


@_WINDOWS
@pytest.mark.parametrize("request_bytes,mode", [
    pytest.param(b"{}", "wait", id="child-exit"),
    pytest.param(b"x" * 131072, "wait", id="blocked-stdin"),
    pytest.param(b"{}", "orphan", id="root-exited-before-pipe-eof"),
])
def test_deadline_returns_closed_error_and_reaps_only_the_started_tree(tmp_path, monkeypatch, request_bytes, mode):
    exe = _build_helper_fixture(tmp_path)
    marker = tmp_path / "started-pids.txt"
    _manifest(tmp_path, exe)
    monkeypatch.setattr(claw_pc_browser_helper, "BROWSER_HELPER_TIMEOUT_MS", 3000)
    with subprocess.Popen([str(exe), "--fixture-leaf"], creationflags=subprocess.CREATE_NO_WINDOW) as peer:
        start = time.monotonic()
        try:
            response = _run(tmp_path, _fixture_command(request_bytes),
                            extra_env={"BR105_TEST_PIDS": str(marker), "BR105_TEST_MODE": mode})
            elapsed = time.monotonic() - start
            assert response.stderr == b""
            assert response.returncode == 1
            assert json.loads(response.stdout) == {"ok": "false", "code": "browser_child_timeout"}
            assert len(set(marker.read_text(encoding="ascii").split())) == 2
            assert peer.poll() is None, "timeout terminated a same-image process outside the fixture tree"
            assert elapsed < 12
        finally:
            if peer.poll() is None:
                peer.kill()
            assert _live_fixture_pids(marker, exe) == [], "the timeout left a process from the fixture tree"
