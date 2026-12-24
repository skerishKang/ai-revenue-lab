"""When the bytes of a member's own file must leave the queue's disk (#9124 files).

A whole-file read and a part of a document make the helper report the file itself. What the member asked
for is the text read from it; the file is only on its way. So its inbox does not wait the day an ordinary
job's output may wait for a late reader:

* it goes the moment the result is recorded, not at the helper's next report;
* it goes when nobody can want it any more: the job ended, or its deadline passed. A read changes nothing
  on the PC, so a late answer is worth nothing and the member simply reads again;
* a helper that goes on reporting such a job is told it is released and drops its own copy as well.

A picture of the member's screen is held no longer than such a file, for the same reasons. What an input
(a click, a text, a combo) answered is not: that is the only trace of something that may have happened.

An ordinary command keeps the rule it had: its output is the only trace of something that already ran.
"""
from __future__ import annotations

from padiem_ai_core.pc_file_op_wire import OP_READ_DOCUMENT, decode_file_op

#: What the two questions below need of a dispatch row.
COLUMNS = ("kind, command_text, state, expires_at, COALESCE(user_mode,0) AS user_mode")


def brings_a_file(row) -> bool:
    """Whether this job's reported output is a file of the member, not the answer read from it."""
    if row["user_mode"]:
        return False
    if row["kind"] == "read" or (row["kind"] == "desktop" and row["command_text"] == "desktop:capture"):
        return True
    operation = decode_file_op(row["command_text"])
    return operation is not None and operation["op"] == OP_READ_DOCUMENT


def nobody_waits(row, moment: str) -> bool:
    """Whether such a job is over: it ended, or the time it was given has passed."""
    return row["state"] not in ("pending", "received") or row["expires_at"] <= moment


__all__ = ["COLUMNS", "brings_a_file", "nobody_waits"]
