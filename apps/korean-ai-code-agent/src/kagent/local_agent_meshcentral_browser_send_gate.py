"""Hold the official MeshCtrl browser `runcommands` at its WebSocket send.

Only the host's private stdin pipe can deliver the browser script. The official
CLI owns authentication and all other fields of the request. An incompatible
client that never calls this send hook cannot obtain the browser script.
"""
from __future__ import annotations

import json
import secrets
from typing import BinaryIO, Callable

from .local_agent_meshcentral_private_reader import _MESHCTRL_FLUSH_BARRIER, _PASSWORD_MARKER


class BrowserSendCancelled(Exception):
    """The held request has not been sent; the owner stopped it."""


class BrowserCancelUnconfirmed(Exception):
    """#105: the held request is not sent; the stop query gave no confirmed answer."""


_READY = b"\x00PADIEM_BROWSER_READY:"
# Like the user-helper heartbeat bootstrap, resolve and wrap the same installed ws
# that MeshCtrl loads. MeshCtrl's minimist parses the unvalued --run as true; it
# is a slot, not a command. Even if the client bypasses this hook, its argv has
# no browser script, and the server's runcommands requires cmds to be a string.
_BOOTSTRAP = _MESHCTRL_FLUSH_BARRIER + "const passwordMarker=" + json.dumps(_PASSWORD_MARKER) + ";" + r"""
(() => {
    const fs = require('node:fs');
    const abort = () => { realExit(1); };
    function take(size) {
        const bytes = Buffer.alloc(size);
        for (let offset = 0; offset < size;) {
            const n = fs.readSync(0, bytes, offset, size - offset, null);
            if (!n) throw new Error();
            offset += n;
        }
        return bytes;
    }
    function receive() {
        return JSON.parse(take(take(4).readUInt32BE()).toString('utf8'));
    }
    try {
        const [nonce, password, expectedNode, expectedRunAs] = receive();
        if (!/^[0-9a-f]{32}$/.test(nonce)) return abort();
        if (password !== null) {
            const i = process.argv.indexOf(passwordMarker);
            if (i < 0 || process.argv[i - 1] !== '--loginpass') return abort();
            process.argv[i] = password;
        }
        const localRequire = require('node:module').createRequire(require('node:path').resolve(process.argv[1]));
        const wsPath = localRequire.resolve('ws');
        const WebSocket = localRequire(wsPath);
        if (typeof WebSocket.prototype.send !== 'function') return abort();
        let requested = false;
        const Guarded = class extends WebSocket {
            send(data, ...args) {
                let outgoing = data;
                try {
                    const frame = JSON.parse(data);
                    if (frame.action === 'runcommands') {
                        if (requested || typeof data !== 'string' || Object.keys(frame).length !== 7 ||
                            frame.cmds !== true || !Array.isArray(frame.nodeids) ||
                            frame.nodeids.length !== 1 || frame.nodeids[0] !== expectedNode ||
                            frame.type !== 2 || frame.runAsUser !== expectedRunAs || frame.reply !== true ||
                            typeof frame.responseid !== 'string' || !frame.responseid) return abort();
                        requested = true;
                        fs.writeSync(1, '\x00PADIEM_BROWSER_READY:' + nonce + '\x00');
                        // No event-loop work or inbound WebSocket frame can provide this permit.
                        const script = receive();
                        if (typeof script !== 'string' || !script) return abort();
                        frame.cmds = script;
                        outgoing = JSON.stringify(frame);
                    }
                } catch (_) { return abort(); }
                return super.send(outgoing, ...args);
            }
        };
        require.cache[wsPath].exports = Guarded;
        if (localRequire('ws') !== Guarded) return abort();
        require(process.argv[1]);
    } catch (_) { abort(); }
})();"""


def _write(pipe: BinaryIO, value: object) -> None:
    data = json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    pipe.write(len(data).to_bytes(4, "big") + data)
    pipe.flush()


class BrowserSendGate:
    """Single-use permit, with no command bytes in the client before release."""

    def __init__(self, argv: list[str], password: str | None, probe: Callable[[], bool] | None):
        self.argv = argv.copy()
        i = len(self.argv) - 2  # The operand is followed by optional run-as flags and --reply.
        while self.argv[i] in ("--runasuser", "--runasuseronly"):
            i -= 1
        if self.argv[i - 4] != "--id" or self.argv[i - 2:i] != ["--powershell", "--run"]:
            raise ValueError("unexpected browser command argument layout")
        self._script = self.argv.pop(i)
        self.argv[2] = _BOOTSTRAP
        nonce = secrets.token_hex(16)
        self._marker = _READY + nonce.encode("ascii") + b"\x00"
        node = self.argv[i - 3]
        run_as = 0
        if "--runasuser" in self.argv[i:]:
            run_as = 1
        elif "--runasuseronly" in self.argv[i:]:
            run_as = 2
        self._initial = nonce, password, node, run_as
        self._probe = probe
        self._tail = b""
        self._pipe: BinaryIO | None = None
        self.released = False

    def start(self, pipe: BinaryIO | None) -> None:
        if pipe is None:
            raise ValueError("the browser send gate needs a private stdin pipe")
        self._pipe = pipe
        _write(pipe, self._initial)

    def on_output(self, chunk: bytes, deadline: float | None, now: Callable[[], float]) -> bytes:
        # A console reply can print arbitrary bytes. Only the randomly tagged
        # marker the child learned through its private pipe requests a decision.
        joined = self._tail + chunk
        pos = joined.find(self._marker)
        if pos < 0:
            self._tail = joined[-(len(self._marker) - 1):]
            return b""
        if self._probe is None or self._pipe is None:
            raise BrowserCancelUnconfirmed("the browser send gate needs a cancel probe and private pipe")
        try:
            decision = self._probe()
        except Exception as exc:
            # A query that fails or times out is not the owner's "not cancelled".
            raise BrowserCancelUnconfirmed("the browser cancel query gave no answer") from exc
        if decision is True:
            raise BrowserSendCancelled
        if decision is not False:
            raise BrowserCancelUnconfirmed("the browser cancel decision was not a boolean")
        if deadline is not None and now() >= deadline:
            return b""
        # This is the last local ordering point, not a transaction with the
        # cancellation store. A subsequent stop may race the released send.
        self.released = True
        _write(self._pipe, self._script)
        self.close()
        return joined[pos + len(self._marker):]

    def close(self) -> None:
        if self._pipe is not None:
            try:
                self._pipe.close()
            except OSError:
                pass  # Never mask a deny/refusal with a broken child pipe.
            self._pipe = None
