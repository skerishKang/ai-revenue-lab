"""Exercise the staged PowerShell and MeshCtrl transports around the helper pipe."""
from __future__ import annotations

import base64
import os
import queue
import shutil
import subprocess
import sys
import threading

import pytest

from kagent.local_agent_mesh_user_heartbeat import (
    HELPER_HEARTBEAT,
    USER_HELPER_TRANSPORT_HEARTBEAT_PS,
    runcommand_heartbeat_bootstrap,
)
from kagent.local_agent_meshcentral_command_port import (
    _file_dispatch_console_script,
    _read_some,
)

TOKEN = "1" * 16
NODE = "node/domain/right"


def test_meshctrl_forwards_only_fresh_progress_from_this_node(tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is required to run the MeshCtrl bootstrap")
    package = tmp_path / "node_modules" / "ws"
    package.mkdir(parents=True)
    (package / "index.js").write_text(
        "module.exports = require('node:events').EventEmitter;\n", encoding="utf-8",
    )
    cli = tmp_path / "meshctrl.js"
    cli.write_text(
        r"""
const socket = new (require('ws'))();
const pulse = '__PADIEM_USER_HELPER_ALIVE__:1111111111111111:';
const send = (nodeid, value, type = 'console') =>
    socket.emit('message', Buffer.from(JSON.stringify({ action: 'msg', type, nodeid, value })));
send('node/domain/wrong', pulse + '20\n');
send('node/wrong/right', pulse + '20\n');
send('node/domain/right', pulse + '20\n', 'runcommands');
send('node/domain/right', '__PADIEM_USER_HELPER_ALIVE__:2222222222222222:20\n');
send('node/domain/right', pulse + '1\r');
send('node/domain/right', '\n');
send('node/domain/right', pulse + '1\n');
send('node/domain/right', pulse + '2\r\n' + pulse + '3\n');
process.stdout.write('buffered-reply');
""",
        encoding="utf-8",
    )
    command = runcommand_heartbeat_bootstrap(NODE, TOKEN) + "require(process.argv[1]);"
    proc = subprocess.run([node, "-e", command, str(cli)], capture_output=True, timeout=10, check=True)
    assert proc.stdout == HELPER_HEARTBEAT * 3 + b"buffered-reply"


@pytest.mark.skipif(os.name != "nt", reason="the agent stages a Windows PowerShell -File child")
def test_staged_file_forwards_a_line_before_the_helper_reply(tmp_path):
    powershell = shutil.which("powershell.exe")
    assert powershell
    gate = tmp_path / "finish"
    client = tmp_path / "staged.ps1"
    gate_ps = str(gate).replace("'", "''")
    client.write_text(
        "$frame=[PSCustomObject]@{status='started'}\n"
        + USER_HELPER_TRANSPORT_HEARTBEAT_PS
        + "\n$watch=[Diagnostics.Stopwatch]::StartNew()\n"
        + f"while (!(Test-Path -LiteralPath '{gate_ps}')) {{\n"
        + "  if ($watch.ElapsedMilliseconds -gt 10000) { throw 'test gate expired' }\n"
          "  Start-Sleep -Milliseconds 50\n}\n"
          "$frame.status='running'\n"
        + USER_HELPER_TRANSPORT_HEARTBEAT_PS
        + "\nWrite-Output '{\"status\":\"ok\"}'\n",
        encoding="utf-8-sig",
    )
    staged = _file_dispatch_console_script("$null", "dsp_" + "0" * 32, None, pid_token=TOKEN)
    invocation, = (line for line in staged.splitlines() if "-File $__fp" in line)
    client_ps = str(client).replace("'", "''")
    script = f"$__fp='{client_ps}'; {invocation}; [Console]::WriteLine($__o.Trim())"
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    output = queue.Queue()
    with subprocess.Popen(
        [powershell, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as process:
        def read_lines():
            for line in process.stdout:
                output.put(line.rstrip(b"\r\n"))

        reader = threading.Thread(target=read_lines, daemon=True)
        reader.start()
        try:
            prefix = HELPER_HEARTBEAT + b":" + TOKEN.encode("ascii") + b":"
            assert output.get(timeout=10) == prefix + b"1"
            assert process.poll() is None
            gate.touch()
            assert output.get(timeout=5) == prefix + b"2"
            assert output.get(timeout=5) == b'{"status":"ok"}'
            assert process.wait(timeout=5) == 0
            reader.join(timeout=1)
            assert not reader.is_alive()
            assert output.empty()
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)


@pytest.mark.skipif(os.name == "nt", reason="the executor polls child pipes on Linux")
def test_pipe_read_returns_small_live_write_without_waiting_for_process_exit():
    script = "import sys; print('pulse', flush=True); sys.stdin.readline()"
    with subprocess.Popen(
        [sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
    ) as child:
        # Always unblock the child even if the old buffered read is used.
        release = threading.Timer(4, child.stdin.close)
        release.start()
        try:
            assert _read_some(child, 2) == b"pulse\n"
            assert release.is_alive() and child.poll() is None
        finally:
            release.cancel()
            release.join(timeout=1)
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
