"""When each step of one PC command happened inside the official client's run.

The journal had ``spawn`` and ``reply`` and nothing between them, so a slow command could not say
whether the client was starting, the PC was starting PowerShell, the command was running or this
host was waiting for a client that had already printed everything. The client now says it itself:

* a few lines put in front of its bootstrap look at the WebSocket messages the client already
  sends and receives, and write one short word per step to standard error. Standard output, which
  carries the PC's answer, is not touched, and ``meshctrl.js`` is the installed file as it is;
* the same read that waits for the answer reads those words and hands them to the phase journal.

A word is one of a closed list. Nothing of the command, its output, a path, an account or a device
is written, and a client in which this cannot be set up runs exactly as before without the words.

The PC's own steps come from the console text the agent sends while the command runs: the line the
wrapper prints first (its pid, under a token made for this run) means PowerShell is up, and its exit
line means the command is over. The answer itself follows when PowerShell has ended.

``answer_complete`` is the other half: the answer is whole once this run's own frame and the line with
its exit code have arrived. The wait ends there and the client is ended at once: by then the PC's
PowerShell has already ended, so nothing on the PC depends on the client any more.
"""
from __future__ import annotations

import json
import os
from typing import Any, Callable

from . import local_agent_mesh_command_phases as phases
from .local_agent_meshcentral_envelope import ENVELOPE_PREFIX, EXIT_SENTINEL
from .local_agent_meshcentral_pid_handshake import PID_HANDSHAKE_PREFIX

_WORD = "\x00PADIEM_CLIENT:"
#: What the client may say, and the journal's name for it.
CLIENT_STEPS = {
    "up": phases.CLIENT_UP, "login": phases.MESH_LOGIN, "sent": phases.COMMAND_SENT,
    "first": phases.PC_FIRST, "shell": phases.PC_SHELL_UP, "done": phases.PC_DONE,
    "answer": phases.PC_ANSWER,
}
_MARKS_JS = r"""(() => {
    const fs = require('node:fs');
    const said = new Set();
    const say = (word) => {
        if (said.has(word)) return;
        said.add(word);
        try { fs.writeSync(2, WORD + word + '\n'); } catch (_) {}
    };
    say('up');
    try {
        const localRequire = require('node:module').createRequire(require('node:path').resolve(process.argv[1]));
        const wsPath = localRequire.resolve('ws');
        const WebSocket = localRequire(wsPath);
        let responseId = null;
        require.cache[wsPath].exports = class extends WebSocket {
            constructor(...args) {
                super(...args);
                this.on('message', (packet) => {
                    try {
                        const text = Buffer.isBuffer(packet) ? packet : Buffer.from(String(packet));
                        if (!said.has('login') && (text.includes('"action":"serverinfo"') || text.includes('"action":"userinfo"'))) say('login');
                        if (responseId === null) return;
                        if (text.includes(responseId)) { say('first'); say('answer'); return; }
                        if (!text.includes('"type":"console"') || !text.includes(NODE)) return;
                        say('first');
                        if (SHELL !== null && text.includes(SHELL)) say('shell');
                        if (said.has('shell') && text.includes(EXIT)) say('done');
                    } catch (_) {}
                });
            }
            send(data, ...args) {
                const sent = super.send(data, ...args);
                try {
                    if (responseId === null && typeof data === 'string' && data.includes('"runcommands"')) {
                        const frame = JSON.parse(data);
                        if (frame.action === 'runcommands' && typeof frame.responseid === 'string' && frame.responseid) {
                            responseId = frame.responseid;
                            say('sent');
                        }
                    }
                } catch (_) {}
                return sent;
            }
        };
    } catch (_) {}
})();
"""


def with_marks(argv: list[str], node_ref: str | None, pid_token: str | None) -> list[str]:
    """The same client command line, whose bootstrap first sets up the words above."""
    if not node_ref:
        return argv
    match argv:
        case ["node", "-e", bootstrap, *arguments]:
            return ["node", "-e", _marks(node_ref, pid_token) + bootstrap, *arguments]
    return argv


def _marks(node_ref: str, pid_token: str | None) -> str:
    # The server names a device in full in what it sends; the caller may hold the last part only.
    device = json.dumps(node_ref.split("/")[-1])[1:]
    shell = None if pid_token is None else PID_HANDSHAKE_PREFIX + pid_token + "="
    names = {"WORD": _WORD, "NODE": device, "SHELL": shell, "EXIT": EXIT_SENTINEL}
    head = "".join("const %s=%s;" % (name, json.dumps(value)) for name, value in names.items())
    return _MARKS_JS.replace("(() => {", "(() => {" + head, 1)


def answer_complete(chunks: list[bytes], envelope_tag: str | None) -> bool:
    """True once this run's own frame and its whole exit line are among the bytes read.

    A frame that is cut anywhere, an exit code whose line has not ended, or a frame of another
    run is not an answer: the wait goes on until the client ends, as it always did.
    """
    if envelope_tag is None or not chunks:
        return False
    sentinel = EXIT_SENTINEL.encode("ascii")
    # Looked for in the newest read and the one before it: the line may have come in two parts.
    if sentinel not in b"".join(chunks[-2:]):
        return False
    data = b"".join(chunks)
    marker = ENVELOPE_PREFIX.encode("ascii")
    own = marker + envelope_tag.encode("ascii") + b":"
    start = data.find(own)
    if start < 0:
        return False
    end = data.find(sentinel, start)
    other = data.find(marker, start + len(own))
    return end >= 0 and data.find(b"\n", end) >= 0 and not 0 <= other < end


class WatchedClient:
    """One started client: its process, with the words it says turned into phases."""

    def __init__(self, process: Any, phase: Callable[..., None], *, speaks: bool = True) -> None:
        self._process, self._phase = process, phase
        self._words = b""
        self._listening = speaks  # False: started without the words, its standard error is left alone
        self._ended = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._process, name)

    def poll(self) -> Any:
        code = self._process.poll()
        if code is not None:
            self._say_ended()
        return code

    def read_some(self, plain_read: Callable[[Any, float], bytes], seconds: float) -> bytes:
        """One bounded read of the answer; the words that came with it are journaled first."""
        import selectors
        import time

        try:
            out, words = self._process.stdout, self._process.stderr
            out.fileno()
            descriptor = words.fileno()
        except Exception:
            # Not two OS pipes (a test double): read as before, without the words.
            return plain_read(self._process, seconds)
        deadline = time.monotonic() + seconds
        with selectors.DefaultSelector() as selector:
            selector.register(out, selectors.EVENT_READ)
            if self._listening:
                selector.register(words, selectors.EVENT_READ)
            while (remaining := deadline - time.monotonic()) > 0:
                ready = {key.fileobj for key, _ in selector.select(remaining)}
                if words in ready and not self._hear(descriptor):
                    selector.unregister(words)
                if out in ready:
                    return getattr(out, "read1", out.read)(65536) or b""
        return b""

    def _hear(self, descriptor: int) -> bool:
        """Read what the client said; False when it can say nothing more."""
        said = os.read(descriptor, 65536)
        if not said:
            self._listening = False
            return False
        *lines, self._words = (self._words + said).split(b"\n")
        # Anything else on standard error is the client's own and is not kept.
        self._words = self._words[-len(_WORD) * 2:]
        for line in lines:
            head, _, word = line.rpartition(_WORD.encode("ascii"))
            step = CLIENT_STEPS.get(word.decode("ascii", "replace")) if head or line != word else None
            if step is not None:
                self._phase(step)
        return True

    def _say_ended(self) -> None:
        if not self._ended:
            self._ended = True
            self._phase(phases.CLIENT_EXIT)

    def end(self) -> None:
        """The answer is whole: end the client now, collect it and close its pipes."""
        try:
            if self.poll() is None:
                self._process.kill()
            self._process.wait()
            self._say_ended()
            for pipe in (self._process.stdout, self._process.stderr):
                pipe.close()
        except Exception:
            pass  # The answer was already read; nothing here may change it.


__all__ = ["CLIENT_STEPS", "WatchedClient", "answer_complete", "with_marks"]
