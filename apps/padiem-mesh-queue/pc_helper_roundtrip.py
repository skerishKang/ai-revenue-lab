"""One line for every PC job a helper ran, written when its result is kept: where its time went.

    pc_helper_roundtrip dispatch=<8> by=<chat|executor> outcome=<word> pickup_ms=<n> pre_run_ms=<n> run_ms=<n> store_ms=<n> reports=<n>

* ``pickup``: the job was given to the helper's path -> a helper took it (the attempt that ran it).
* ``pre_run``: it was taken -> its first report came in. A helper says "started" before it starts
  the command, so this is the way to the PC and back and what the helper does before it runs.
* ``run``: first report -> final report came in.
* ``store``: final report came in -> the result was kept; the time ``pc_helper_result=settled`` says.
* ``reports``: how many reports the job came in.

All of them are this queue's own times of the job, read from the rows it keeps anyway; nothing new
is stored for the line. A time that is missing, or an end before its start, is ``-``. Of the job the
line carries the first eight characters of its number and nothing else: no PC, no owner, no command.
"""
from __future__ import annotations

from datetime import datetime, timezone

_STEPS = (("pickup_ms", "assigned_at", "taken_at"), ("pre_run_ms", "taken_at", "first_at"),
          ("run_ms", "first_at", "last_at"), ("store_ms", "last_at", "kept_at"))


def _moment(value) -> datetime | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def roundtrip_line(dispatch_id, times, *, by, outcome, kept_at) -> str:
    """The line for one kept job. ``times``: the report inbox's ``unsettled_times`` of it."""
    seen = {name: _moment(value) for name, value in {**times, "kept_at": kept_at}.items()}
    spans = []
    for name, start, end in _STEPS:
        start, end = seen.get(start), seen.get(end)
        spans.append("%s=%s" % (name, "-" if start is None or end is None or end < start
                                else int((end - start).total_seconds() * 1000)))
    told = times.get("next_seq")
    return "pc_helper_roundtrip dispatch=%s by=%s outcome=%s %s reports=%s" % (
        str(dispatch_id)[4:12], by, outcome, " ".join(spans), told - 1 if type(told) is int and told >= 1 else "-")
