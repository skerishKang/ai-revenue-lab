"""Run the exact reference launcher under Windows PowerShell."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from app.mcp_gateway_shell import build_pc_shell_command
from app.oracle_mesh_shell_input import shell_input_script

REPO = Path(__file__).resolve().parents[3]
POWERSHELL = shutil.which("powershell.exe")
TEST_PORT = 13_080  # Chat's documented 8080 + 5000.
CLAIM = {"dispatch_id": "fixture"}


def run_reference(tmp_path, *, shell, command, cwd, expected=None, env=None, stdin=None):
    # A clean HOME keeps user profile files out of the expected bytes; the
    # system-wide login profile still runs, as it does for the short path.
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    run_env = {**os.environ, "HOME": str(home), **(env or {})}
    raw = json.dumps({"shell": shell, "command": command, "cwd": str(cwd)},
                     ensure_ascii=False).encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    observed = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            observed.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *_):
            pass

    with HTTPServer(("127.0.0.1", TEST_PORT), Handler) as server:
        server.timeout = 15
        thread = threading.Thread(target=server.handle_request, daemon=True)
        thread.start()
        path = tmp_path / "reference-launcher.ps1"
        script = shell_input_script(f"http://127.0.0.1:{TEST_PORT}/shell-input",
                                    CLAIM, digest if expected is None else expected)
        assert command not in script
        assert str(cwd) not in script
        # Windows PowerShell 5.1 must read the same script bytes as the PC.
        path.write_text(script, encoding="utf-8-sig")
        try:
            result = subprocess.run(
                [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                 "-File", str(path)],
                capture_output=True, timeout=25, check=False, env=run_env, stdin=stdin,
            )
        finally:
            thread.join(timeout=16)
    assert not thread.is_alive() and observed == [CLAIM]
    return result


@pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
@pytest.mark.parametrize("shell", ["powershell", "cmd", "bash"])
def test_more_than_50000_characters_run_using_the_original_shell(tmp_path, shell):
    if shell == "powershell":
        command = "#" + "x" * 60_000 + "\n[Console]::WriteLine('finished'); [Console]::Error.WriteLine('diagnostic'); exit 9"
    elif shell == "cmd":
        command = "@echo off\r\n" + ("rem " + "x" * 100 + "\r\n") * 600
        command += "echo finished\r\necho diagnostic 1>&2\r\nexit /b 9\r\n"
    else:
        command = "#" + "x" * 60_000 + "\nprintf 'finished\\n'; printf 'diagnostic\\n' >&2; exit 9\n"
    assert len(command) > 50_000
    result = run_reference(tmp_path, shell=shell, command=command, cwd=tmp_path)
    if shell == "bash" and result.returncode == 127 and not shutil.which("git.exe"):
        pytest.skip("Git for Windows is unavailable")
    assert result.returncode == 9, (result.stdout, result.stderr)
    assert result.stdout.strip() == b"finished"
    assert result.stderr.strip() == b"diagnostic"


@pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
@pytest.mark.parametrize("shell", ["powershell", "bash"])
def test_50000_korean_characters_execute_the_received_bytes(tmp_path, shell):
    """The run file's own SHA-256 equals the staged material, Korean included."""
    padding = "#" + "가" * 50_000 + "\n"
    if shell == "powershell":
        command = padding + (
            "$b=[IO.File]::ReadAllBytes($env:PADIEM_SHELL_INPUT_FILE)\n"
            "$h=[Security.Cryptography.SHA256]::Create()\n"
            "[Console]::WriteLine([BitConverter]::ToString("
            "$h.ComputeHash($b)).Replace('-','').ToLower())\n"
            "[Console]::WriteLine('한글 완료')\n"
        )
        # PowerShell 5.1 reads the file through its UTF-8 BOM.
        expected = hashlib.sha256(b"\xef\xbb\xbf" + command.encode("utf-8")).hexdigest()
    else:
        command = padding + (
            'sha256sum < "$PADIEM_SHELL_INPUT_FILE" | cut -d" " -f1\n'
            "printf '한글 완료\\n'\n"
        )
        expected = hashlib.sha256(command.encode("utf-8")).hexdigest()
    assert len(command) > 50_000
    result = run_reference(tmp_path, shell=shell, command=command, cwd=tmp_path)
    if shell == "bash" and result.returncode == 127 and not shutil.which("git.exe"):
        pytest.skip("Git for Windows is unavailable")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.decode("utf-8").splitlines() == [expected, "한글 완료"]
    assert result.stderr == b""


@pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
def test_short_and_long_bash_run_in_the_same_login_environment(tmp_path):
    """The inline (`-lc`) and reference (`--login file`) paths agree on PATH."""
    # No backslashes: the inline path passes the command as one native argument.
    probe = (
        'echo "PATH=$PATH"; command -v ls; command -v grep; command -v sed; '
        'echo "PROBE_ENV=$PADIEM_ENV_PROBE"; echo "PROFILE_MARK=$PROFILE_MARK"'
    )
    env = {"PADIEM_ENV_PROBE": "shared-9124"}
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    (home / ".bash_profile").write_text("export PROFILE_MARK=loaded\n", encoding="utf-8")
    sys.path.insert(0, str(REPO / "apps/korean-ai-code-agent/src"))
    from kagent.local_agent_meshcentral_command_port import _wrap
    from kagent.local_agent_shell_streams import read_system_shell_streams

    wrapped = build_pc_shell_command(
        {"command": probe, "cwd": str(tmp_path), "shell": "bash"})
    encoded = base64.b64encode(_wrap(wrapped).encode("utf-16-le")).decode("ascii")
    inline = subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-EncodedCommand", encoded],
        capture_output=True, timeout=35, check=False, stdin=subprocess.DEVNULL,
        env={**os.environ, "HOME": str(tmp_path / "home"), **env},
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    frame = re.search(rb"(?m)^PADIEM_B64=([A-Za-z0-9+/=]*)\r?$", inline.stdout)
    assert frame is not None, (inline.stdout, inline.stderr)
    inline_stdout, _inline_stderr = read_system_shell_streams(base64.b64decode(frame[1]))

    long_command = "#" + "가" * 50_000 + "\n" + probe
    long = run_reference(tmp_path, shell="bash", command=long_command, cwd=tmp_path, env=env)
    if long.returncode == 127 and not shutil.which("git.exe"):
        pytest.skip("Git for Windows is unavailable")
    assert long.returncode == 0, (long.stdout, long.stderr)

    expected = inline_stdout.replace(b"\r\n", b"\n")
    assert long.stdout.replace(b"\r\n", b"\n") == expected
    lines = expected.decode("utf-8").splitlines()
    assert lines[0].startswith("PATH=") and "/usr/bin" in lines[0]
    assert lines[-2:] == ["PROBE_ENV=shared-9124", "PROFILE_MARK=loaded"]
    assert len(lines) == 6 and all(lines[1:4])


@pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
def test_a_login_profile_that_reads_stdin_does_not_hold_the_reference(tmp_path):
    """A profile blocking on stdin gets EOF from the closed child pipe."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    (home / ".bash_profile").write_text("read -r ignored || true\n", encoding="utf-8")
    read_fd, write_fd = os.pipe()
    try:
        result = run_reference(
            tmp_path, shell="bash", command="echo finished", cwd=tmp_path,
            stdin=read_fd,
        )
    finally:
        os.close(read_fd)
        os.close(write_fd)
    if result.returncode == 127 and not shutil.which("git.exe"):
        pytest.skip("Git for Windows is unavailable")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.strip() == b"finished"


@pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
def test_process_refusal_exposes_native_error_for_the_complete_working_directory(tmp_path):
    long_path = tmp_path / ("folder" * 600)
    with pytest.raises(OSError) as native:
        subprocess.run([POWERSHELL, "-NoProfile", "-Command", "exit"], cwd=long_path,
                       capture_output=True, timeout=10, check=False)
    result = run_reference(tmp_path, shell="powershell", command="'must not run'", cwd=long_path)
    assert result.returncode == 1 and not result.stdout
    error_code = f"windows_error_{native.value.winerror}: ".encode("ascii")
    assert result.stderr.startswith(error_code)
    assert result.stderr[len(error_code):].strip()


@pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
def test_digest_mismatch_cannot_execute_the_downloaded_body(tmp_path):
    result = run_reference(tmp_path, shell="powershell", command="'must not run'",
                           cwd=tmp_path, expected="0" * 64)
    assert result.returncode == 1 and not result.stdout
    assert b"pc_shell_input_digest_mismatch" in result.stderr


@pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
def test_complete_working_directory_with_spaces_and_unicode_reaches_the_process(tmp_path):
    suffix = " folder \uaced9"
    directory = tmp_path / ("x" * (244 - len(str(tmp_path)) - len(suffix)) + suffix)
    directory.mkdir()
    result = run_reference(
        tmp_path, shell="powershell", command="[Console]::WriteLine([Environment]::CurrentDirectory)",
        cwd=directory,
    )
    assert result.returncode == 0 and not result.stderr
    assert result.stdout.decode("utf-8-sig").strip() == str(directory)
