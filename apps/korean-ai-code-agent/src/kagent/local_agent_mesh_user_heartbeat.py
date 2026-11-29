"""Relay only authenticated, dispatch-specific helper progress from MeshCentral."""
from __future__ import annotations

import json
import re

HELPER_HEARTBEAT = b"__PADIEM_USER_HELPER_ALIVE__"
_PREFIX = HELPER_HEARTBEAT.decode("ascii") + ":"
_REPLY_PROGRESS = re.compile(
    rb"(?:[ \t\r\n]*" + HELPER_HEARTBEAT + rb"(?::[0-9a-f]{16}:[1-9][0-9]{0,11}\r?\n)?)+"
)


def strip_helper_reply_progress(raw: bytes) -> bytes:
    """Remove only complete progress markers before the helper's final reply."""
    prefix = _REPLY_PROGRESS.match(raw)
    return raw[prefix.end():] if prefix else raw

USER_HELPER_TRANSPORT_HEARTBEAT_PS = r"""
    if($frame.status -in @('started','running','stdout','stderr') -and
       $env:PADIEM_USER_HELPER_HEARTBEAT_TOKEN -cmatch '^[0-9a-f]{16}$'){
      $__pulse=1+[long]$__pulse
      $heartbeat=[Text.Encoding]::ASCII.GetBytes(
        '__PADIEM_USER_HELPER_ALIVE__:'+$env:PADIEM_USER_HELPER_HEARTBEAT_TOKEN+':'+$__pulse+[char]13+[char]10)
      $output=[Console]::OpenStandardOutput()
      $output.Write($heartbeat,0,$heartbeat.Length)
      $output.Flush()
    }"""


def staged_file_invocation(heartbeat_token: str | None) -> str:
    """Forward progress from the child as it arrives; buffer the answer as before."""
    capture = ""
    if heartbeat_token is not None:
        # pid_token comes from the port's per-dispatch random handshake.
        if len(heartbeat_token) != 16 or any(c not in "0123456789abcdef" for c in heartbeat_token):
            raise ValueError("invalid helper heartbeat token")
        capture = (
            " | ForEach-Object { if ($_ -cmatch '^" + _PREFIX + heartbeat_token
            + ":[1-9][0-9]*$') { [Console]::WriteLine($_); [Console]::Out.Flush() }"
            " else { $_ } }"
        )
    token = heartbeat_token or ""
    return (
        "$env:PADIEM_USER_HELPER_HEARTBEAT_TOKEN='" + token + "'; "
        "try { $__o=(& ($PSHOME+'\\powershell.exe') -NoProfile -NonInteractive"
        " -ExecutionPolicy Bypass -File $__fp 2>&1" + capture + " | Out-String) }"
        " catch { $__o=($_ | Out-String) }"
    )


def runcommand_heartbeat_bootstrap(node_ref: str, heartbeat_token: str) -> str:
    """Observe MeshCtrl's existing console events on its authenticated connection.

    The final runcommands reply is buffered by MeshAgent. Its separate console
    events are live, but the official CLI ignores those without a response ID.
    Reuse its WebSocket and forward only this node's increasing progress frames.
    """
    return (
        "(() => {\n"
        f"const node = {json.dumps(node_ref)};\n"
        f"const prefix = {json.dumps(_PREFIX + heartbeat_token + ':')};\n"
        f"const heartbeat = {json.dumps(HELPER_HEARTBEAT.decode('ascii'))};\n"
        + r"""
const localRequire = require('node:module').createRequire(require('node:path').resolve(process.argv[1]));
const wsPath = localRequire.resolve('ws');
const WebSocket = localRequire(wsPath);
let last = 0;
let remainder = '';
require.cache[wsPath].exports = class extends WebSocket {
    constructor(...args) {
        super(...args);
        this.on('message', (packet) => {
            let data;
            try { data = JSON.parse(packet); } catch (_) { return; }
            if (!data || data.action !== 'msg' || data.type !== 'console' ||
                typeof data.nodeid !== 'string' || typeof data.value !== 'string') return;
            if (data.nodeid !== node &&
                (node.includes('/') || data.nodeid.split('/').pop() !== node)) return;

            const lines = (remainder + data.value).split('\n');
            remainder = lines.pop();
            if (remainder.length > prefix.length + 13) remainder = '';
            for (const line of lines) {
                const frame = line.trim();
                if (!frame.startsWith(prefix)) continue;
                const seq = frame.slice(prefix.length);
                if (!/^[1-9][0-9]{0,11}$/.test(seq) || Number(seq) <= last) continue;
                last = Number(seq);
                process.stdout.write(heartbeat);
            }
        });
    }
};
})();"""
    )
