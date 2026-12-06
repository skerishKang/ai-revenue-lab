"""#9530 — a short SYSTEM command must run with the same bytes as a long one.

Windows PowerShell 5.1 passes a native argument by wrapping it in quotes
without escaping embedded quotes, and the receiving shell parses the command
line again (MSYS bash eats backslashes, cmd splits on quotes). Passing the
command as one argv therefore rewrote commands: ``\\n`` became ``n`` and a
command with double quotes could lose its spacing. Both paths now write the
command to a file and run that file; these tests pin that the two paths see
the same bytes and produce the same streams.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import pytest

from app.mcp_gateway_shell import build_pc_shell_command
from app.oracle_mesh_shell_input import shell_input_script

REPO = Path(__file__).resolve().parents[3]
POWERSHELL = shutil.which("powershell.exe")
PORT = 13_081  # Chat's documented 8080 + 5001; the reference fixture uses 13080.
CLAIM = {"dispatch_id": "fixture-9530"}

sys.path.insert(0, str(REPO / "apps" / "korean-ai-code-agent" / "src"))
from kagent.local_agent_meshcentral_command_port import _wrap  # noqa: E402
from kagent.local_agent_shell_streams import read_system_shell_streams  # noqa: E402

BASH = "\n".join([
    r"printf '%s' 'a\nb'",
    r"printf '%s' 'a\tb'",
    r"printf '%s' 'C:\path\dir'",
    r"printf '%s' 'a\\b'",
    r"printf '%s' '한글 \n $HOME'",
    'printf \'%s\' "double \\" quote"',
    "printf '%s\\n' line1",
    "printf '%s\\n' line2",
])
CMD = "\r\n".join([
    r"echo a\nb",
    r"echo C:\path\dir",
    r"echo a\\b",
    "echo 한글",
    'echo "double quote"  spaces',
    "echo line1 & echo line2",
])
POWERSHELL_COMMAND = "\n".join([
    r"Write-Output 'a\nb'",
    r"Write-Output 'C:\path\dir'",
    r"Write-Output 'a\\b'",
    "Write-Output '한글'",
    'Write-Output "double `"quote`"  spaces"',
    "Write-Output 'line1'",
    "Write-Output 'line2'",
])
COMMANDS = {"bash": BASH, "cmd": CMD, "powershell": POWERSHELL_COMMAND}


def _inline(tmp_path, shell, command):
    wrapped = build_pc_shell_command(
        {"command": command, "shell": shell, "cwd": str(tmp_path)})
    encoded = base64.b64encode(_wrap(wrapped).encode("utf-16-le")).decode("ascii")
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-EncodedCommand", encoded],
        capture_output=True, timeout=60, check=False, stdin=subprocess.DEVNULL,
        env={**os.environ, "HOME": str(tmp_path / "home")},
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    frame = re.search(rb"(?m)^PADIEM_B64=([A-Za-z0-9+/=]*)\r?$", result.stdout)
    assert frame is not None, (result.stdout, result.stderr)
    out, err = read_system_shell_streams(base64.b64decode(frame[1]))
    return out, err


def _reference(tmp_path, shell, command, cwd):
    """Run the long path exactly as the PC does, without importing a test."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {**os.environ, "HOME": str(home)}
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

    with HTTPServer(("127.0.0.1", PORT), Handler) as server:
        server.timeout = 15
        thread = Thread(target=server.handle_request, daemon=True)
        thread.start()
        path = tmp_path / "reference-launcher.ps1"
        script = shell_input_script(f"http://127.0.0.1:{PORT}/shell-input", CLAIM, digest)
        assert command not in script
        path.write_text(script, encoding="utf-8-sig")
        try:
            result = subprocess.run(
                [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                 "-File", str(path)],
                capture_output=True, timeout=25, check=False, env=env,
                stdin=subprocess.DEVNULL,
            )
        finally:
            thread.join(timeout=16)
    assert not thread.is_alive() and observed == [CLAIM]
    return result


def _normalized(value):
    return (value or b"").replace(b"\r\n", b"\n")


@pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
@pytest.mark.parametrize("shell", ["bash", "cmd", "powershell"])
def test_short_and_reference_paths_produce_the_same_streams(tmp_path, shell):
    (tmp_path / "home").mkdir(exist_ok=True)
    command = COMMANDS[shell]
    out, err = _inline(tmp_path, shell, command)
    long = _reference(tmp_path, shell, command, tmp_path)
    if shell == "bash" and long.returncode == 127 and not shutil.which("git.exe"):
        pytest.skip("Git for Windows is unavailable")
    assert out, (out, err)
    assert _normalized(out) == _normalized(long.stdout)
    assert _normalized(err) == _normalized(long.stderr)


def test_inline_dispatch_still_fits_the_windows_command_line():
    """The file transport must not grow the generated command past 32,767."""
    for shell in COMMANDS:
        command = build_pc_shell_command({"command": "echo x", "shell": shell})
        encoded = base64.b64encode(_wrap(command).encode("utf-16-le"))
        assert len(encoded) < 32_767, (shell, len(encoded))


@pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
def test_short_bash_finishes_when_a_login_profile_reads_stdin(tmp_path):
    (tmp_path / "home").mkdir(exist_ok=True)
    (tmp_path / "home" / ".bash_profile").write_text(
        "read -r ignored || true\n", encoding="utf-8")
    read_fd, write_fd = os.pipe()
    wrapped = build_pc_shell_command(
        {"command": "echo finished", "shell": "bash", "cwd": str(tmp_path)})
    encoded = base64.b64encode(_wrap(wrapped).encode("utf-16-le")).decode("ascii")
    try:
        result = subprocess.run(
            [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-EncodedCommand", encoded],
            capture_output=True, timeout=60, check=False, stdin=read_fd,
            env={**os.environ, "HOME": str(tmp_path / "home")},
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    finally:
        os.close(read_fd)
        os.close(write_fd)
    frame = re.search(rb"(?m)^PADIEM_B64=([A-Za-z0-9+/=]*)\r?$", result.stdout)
    assert frame is not None, (result.stdout, result.stderr)
    out, err = read_system_shell_streams(base64.b64decode(frame[1]))
    if result.returncode == 127 and not shutil.which("git.exe"):
        pytest.skip("Git for Windows is unavailable")
    assert _normalized(out).strip() == b"finished", (out, err)
