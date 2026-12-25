"""Console input helpers for the official MeshCentral command lane.

A Windows PowerShell console fed through ``powershell -command -`` cuts one
stdin line past 65,535 bytes; the blocked console then answers nothing and the
silent-wait bound ends the dispatch as ``timed_out``. Observed 2026-12-18: a
44,520-byte pc_write made a 68,446-byte wrapped line, received 0 bytes for
60 s twice; split 19,838/24,741-byte writes answered in 2-3 s. The command port
routes such a wrapped line through the existing staged-file delivery so every
console line stays short.
"""
from __future__ import annotations

from typing import Any

#: Windows PowerShell console stdin line ceiling, in UTF-8 bytes.
CONSOLE_STDIN_LINE_LIMIT_BYTES = 65_535  # tier-limit-keep: 3 Windows console stdin line ceiling


def console_line_too_long(wrapped: str) -> bool:
    """Whether any line of the wrapped console script exceeds the stdin line ceiling."""
    return any(len(line.encode("utf-8")) > CONSOLE_STDIN_LINE_LIMIT_BYTES
               for line in wrapped.splitlines())


def _read_some(process: Any, timeout_seconds: float) -> bytes:
    """One bounded read from a child's stdout, empty when nothing is ready.

    A client that also says which step it is at reads both of its streams itself.
    """
    watched = getattr(type(process), "read_some", None)
    if watched is not None:
        return watched(process, _read_pipe, timeout_seconds)
    return _read_pipe(process, timeout_seconds)


def _read_pipe(process: Any, timeout_seconds: float) -> bytes:

    import selectors
    import time

    stdout = getattr(process, "stdout", None)
    if stdout is None:
        return b""
    try:
        stdout.fileno()
    except Exception:
        # Not an OS pipe (a test double, or an already-buffered stream): a
        # plain read is the only option and returns whatever is available.
        return stdout.read(65536) or b""
    deadline = time.monotonic() + timeout_seconds
    selector = selectors.DefaultSelector()
    try:
        selector.register(stdout, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return b""
            events = selector.select(remaining)
            if not events:
                return b""
            return getattr(stdout, "read1", stdout.read)(65536) or b""
    finally:
        selector.close()
