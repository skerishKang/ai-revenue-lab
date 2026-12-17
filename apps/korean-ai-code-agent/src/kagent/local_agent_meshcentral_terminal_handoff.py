"""Host-side MeshCentral terminal handoff and console input framing."""
from __future__ import annotations

import os
import time
from typing import Callable

from .local_agent_meshcentral_stop import MeshCentralCommandRefused, TERMINAL_PREQUEUE_LIMIT_BYTES

#: What one terminal session may accumulate on this host. The answer line is a
#: few hundred bytes; the limit only bounds a chatty terminal, and a session that
#: runs past it reports its verdict as unobserved instead of growing without end.
HANDOFF_CAPTURE_LIMIT = 262_144
#: How many bytes the terminal device holds for a client that has not attached its
#: reader yet. This side writes the whole session input before ``meshctrl`` reaches
#: the point where it installs one (`meshctrl.js:2892`, only after the tunnel says
#: connected), and Linux fixes that queue at N_TTY_BUF_SIZE = 4096
#: (`drivers/tty/n_tty.c`) - past it the tail is dropped without a word, which would
#: deliver half a script to a customer PC. A script that cannot fit is refused here.


def _still_the_terminal(fd: int) -> None:
    """Make the terminal device answer only for the PC, not for itself.

    Two termios defaults faked an answer on this lane. ECHO sends every byte written
    to the master straight back to it, so the bytes this side queued - credential line
    and script line - came home as a reply that looked like the PC had spoken (the
    2026-10-29 measurement: a 71-byte mirror, one more byte typed returning two more
    observed). And ICRNL rewrites the carriage return the PC's console needs to submit
    a typed line into a line feed, so the far end received a line that never executed.
    Both are cleared before anything is written. Clearing ECHO also keeps the
    credential out of the bytes this side can ever report.
    """
    import termios

    attrs = termios.tcgetattr(fd)
    attrs[0] &= ~termios.ICRNL
    attrs[3] &= ~termios.ECHO
    termios.tcsetattr(fd, termios.TCSANOW, attrs)


def _terminal_payload(password: str | None, script: str) -> bytes:
    """The credential line, then the script line, submitted the way a console takes it.

    The queue this side writes into is line-oriented: the line feed is what delivers
    the bytes to the client. The console at the far end submits on a carriage return,
    and once the client is in raw mode nothing translates either one - so both, in
    that order, are written down. With key-file login no password line is written.
    """
    prefix = "" if not password else password + "\n"
    return (prefix + script + "\r\n").encode("utf-8")


class _TerminalHandoff:
    """The pty ``meshctrl shell`` insists on, with its input already queued.

    The client reads the credential from standard input and then pipes that same
    stream into the PC's terminal, so the password is one line and the command is
    the bytes after it, and closing the handle ends the session. ``setRawMode`` is
    not a function on a pipe, which is why a terminal device is needed at all.

    The device is quieted before anything is written (see ``_still_the_terminal``),
    and the client's own output is read from this same handle - it is the only place
    the PC's answer can appear.
    """

    def __init__(self, write_bytes: bytes) -> None:
        import pty

        self._master, self.slave = pty.openpty()
        if len(write_bytes) >= TERMINAL_PREQUEUE_LIMIT_BYTES:
            # The queue would drop the tail of it. Refuse instead of sending half a
            # script to a customer machine and calling the answer the PC never had
            # a chance to give a verdict about.
            os.close(self._master)
            os.close(self.slave)
            raise MeshCentralCommandRefused(
                "the terminal queue cannot carry this script"
            )
        self.received = bytearray()
        _still_the_terminal(self.slave)
        os.write(self._master, write_bytes)

    def _pump(
        self,
        seconds: float,
        done: Callable[[bytes], bool] | None = None,
    ) -> None:
        import select

        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if select.select([self._master], [], [], 0.2)[0]:
                try:
                    chunk = os.read(self._master, 65536)
                except OSError:
                    break
                if chunk == b"":
                    break
                if len(self.received) < HANDOFF_CAPTURE_LIMIT:
                    self.received.extend(chunk)
                if done is not None and done(bytes(self.received)):
                    break
        self.close()

    def wait_closed(self, seconds: float) -> None:
        self._pump(seconds)

    def read(self, timeout: float) -> bytes:
        """One bounded read from the terminal; empty when nothing arrived."""
        import select

        try:
            if not select.select([self._master], [], [], timeout)[0]:
                return b""
            return os.read(self._master, 65536)
        except OSError:
            return b""

    def wait_for(self, done: Callable[[bytes], bool], seconds: float) -> bytes:
        """Read the session until the answer is complete, or until the bound ends."""
        self._pump(seconds, done)
        return bytes(self.received)

    def close(self) -> None:
        for handle in (self._master, self.slave):
            try:
                os.close(handle)
            except OSError:
                pass

    def release_slave(self) -> None:
        """Drop this process's copy of the device once the client holds it.

        The client owns the terminal from that moment on. Keeping a second handle
        open here would mean the master never sees the client's exit as the end of
        the stream, and every session would wait out its whole bound.
        """
        try:
            os.close(self.slave)
        except OSError:
            pass
