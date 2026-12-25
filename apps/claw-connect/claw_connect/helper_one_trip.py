"""Fewer requests for a short job on the direct path (#9124, one trip): the helper's half.

What goes over the wire is section 27 of PADIEM_PC_HELPER_DIRECT_9124.md. The helper says at every take that it
knows this. Only a job that then carries ``one_trip`` is handled in the new way; every other job as before.

* The stop read before a start is answered from the take's own answer (``StopWord``), once, and only while that
  answer is young: counted from before the ask was sent, by the clock that never goes back and by the wall clock,
  whichever says longer, so the time a PC slept counts. Later, or when the server was not sure, the server is asked
  as ever. A job whose bytes are still to be fetched starts later than this word is good for, so it never uses it.
* What there is to report when a report's turn comes goes in one request (``bundle``). "Started" goes first and
  alone while the job already runs, and a short job's output and end follow together. Each report keeps the very
  text it would have alone, so anything of a bundle can be sent again alone.
"""
from __future__ import annotations

import json
import time
from typing import Any

ONE_TRIP_HEADER = "X-Padiem-Device-One-Trip"
ONE_TRIP_FIELD = "one_trip"
#: What a server says that does not take several reports in one request, or not this many bytes.
NOT_TOGETHER = frozenset({"helper_report_invalid", "helper_report_too_large"})


class Since:
    """A moment, and how long ago it was."""

    def __init__(self) -> None:
        self._steady, self._wall = time.monotonic(), time.time()

    def seconds(self) -> float:
        return max(time.monotonic() - self._steady, time.time() - self._wall)


class StopWord:
    """Whether the job was stopped, as the answer that brought it said: good once, and not for long."""

    def __init__(self, sent: Since, good_for: int, cancelled: bool | None) -> None:
        self._sent, self._good_for, self._cancelled = sent, good_for, cancelled

    def take(self) -> bool | None:
        said, self._cancelled = self._cancelled, None
        return said if said is not None and self._sent.seconds() < self._good_for else None


def take_word(job: dict, sent: Since) -> StopWord | None:
    """Take the server's word out of a job as it arrived; None when there is none in the known shape."""
    word = job.pop(ONE_TRIP_FIELD, None)
    if (type(word) is not dict or set(word) - {"cancelled"} != {"good_for"} or type(word["good_for"]) is not int
            or type(word.get("cancelled", False)) is not bool):
        return None
    all_here = "input" not in job and job.get("file_data") != {}
    return StopWord(sent, word["good_for"], word.get("cancelled") if all_here else None)


def stop_said(job: dict) -> bool | None:
    """What the job's own word answers to a stop read, or None: ask the server."""
    word = job.get(ONE_TRIP_FIELD)
    return word.take() if isinstance(word, StopWord) else None


def bundle(bodies: list[bytes], room: int) -> tuple[bytes, int]:
    """As many of these reports, from the first on, as fit into ``room`` bytes: (the request's body, how many)."""
    texts, size = [], 0
    for body in bodies:
        text = json.dumps(body.decode("utf-8"))
        size += len(text)
        if texts and size > room:
            break
        texts.append(text)
    return ('{"kind":"bundle","reports":[%s]}' % ",".join(texts)).encode("ascii"), len(texts)


__all__ = ["NOT_TOGETHER", "ONE_TRIP_FIELD", "ONE_TRIP_HEADER", "Since", "StopWord", "bundle", "stop_said", "take_word"]
