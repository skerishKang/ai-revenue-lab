"""A command that starts on a PC also looks at a detached job already running there.

One PC's console serves one exchange at a time (#52), and a detached job is looked at every few
seconds for as long as it runs. Each look is an exchange of its own, so a new command waited for it.
The launch of a new command now runs that look at its end, on the PC, and brings the answer back. A look
that waited while the launch ran is answered by it and is not sent.

* The look is the very script the job sends itself, so the lease it carries to the PC is renewed too.
  Only an ended job's output is left behind when it is larger than one output page: the job then
  fetches it as before, and the new command does not wait for somebody else's long answer.
* The answer is one line under a mark made for this launch, whole or not at all. A launch that fails or
  brings no such line answers nobody, and every job asks for itself as before.
* A launch carries one look: the job that was looked at longest ago. The others ask for themselves.
* A stop is never carried and never skipped.
* Jobs are kept by PC, like the console line itself. Every worker of the pool has a command port of its
  own, and the worker that starts a command is often not the one that watches the running job.
"""
from __future__ import annotations

import base64
import binascii
import re
import secrets
import threading
import time
from typing import Any, Callable, Optional

_PREFIX = "PADIEM_LOOK:"
_guard = threading.Lock()
_watched: dict[str, list["WatchedJob"]] = {}


class WatchedJob:
    """One detached job that is being looked at, for as long as the ``with`` lasts."""

    def __init__(self, node_ref: str, look: Callable[[], str]) -> None:
        self._node = node_ref
        self.look = look
        self.looked_at = time.monotonic()
        self._answer: Optional[tuple[float, bytes]] = None

    def __enter__(self) -> "WatchedJob":
        with _guard:
            _watched.setdefault(self._node, []).append(self)
        return self

    def __exit__(self, *_exc: Any) -> None:
        with _guard:
            jobs = _watched[self._node]
            jobs.remove(self)
            if not jobs:
                del _watched[self._node]

    def answered(self, output: bytes) -> None:
        self.looked_at = time.monotonic()
        self._answer = (self.looked_at, output)

    def answer_since(self, asked: float) -> Optional[bytes]:
        """What a launch saw of this job after ``asked``; each answer is given once."""
        answer, self._answer = self._answer, None
        return answer[1] if answer is not None and answer[0] >= asked else None


def with_look(node_ref: str, launch: str) -> tuple[str, Optional[Callable[[bytes], bytes]]]:
    """The launch with one job's look at its end, and what takes that look out of the answer.

    With no other job to look at, the launch is exactly what it was and there is nothing to take out.
    """
    with _guard:
        job = min(_watched.get(node_ref, ()), key=lambda one: one.looked_at, default=None)
    if job is None:
        return launch, None
    mark = _PREFIX + secrets.token_hex(16) + ":"
    # Nothing the look does can change what the launch has already answered.
    script = (
        "& {\n" + launch + "\n}\n"
        "try { $__look=[string]::Join([Environment]::NewLine,@(& {\n" + job.look() + "\n}))\n"
        "'" + mark + "'+[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($__look))+':end' } catch {}"
    )
    # A PC console may wrap the long line, as it does an answer's own.
    line = re.compile(re.escape(mark.encode("ascii")) + rb"([A-Za-z0-9+/=\r\n]*):end\s*\Z")

    def take(output: bytes) -> bytes:
        head, found, rest = output.partition(mark.encode("ascii"))
        if not found:
            return output
        whole = line.fullmatch(mark.encode("ascii") + rest)
        if whole is not None:
            try:
                job.answered(base64.b64decode(re.sub(rb"[\r\n]", b"", whole[1]), validate=True))
            except binascii.Error:
                pass  # not whole: the job asks for itself
        return head

    return script, take


__all__ = ["WatchedJob", "with_look"]
