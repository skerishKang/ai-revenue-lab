"""Fewer trips between a PC helper and its doors (#9124, one trip).

A short command costs the helper four or five requests: the take, the stop read before it starts, and its
reports one by one. Only the take and one report have to be. While MESH_QUEUE_PC_HELPER_ONE_TRIP=on, and only
for a helper that says it knows both:

* The take answer says whether the job was stopped (``one_trip`` in the job). It is the strict stop read's
  own answer, read from the same row after the claim was made and as the last thing before the answer leaves,
  so a stop that was there by then is always told. What could not be read is not told, and the helper then
  asks as before. The word is good for STOP_GOOD_FOR seconds from when the helper sent the ask that brought
  it: an answer that lay in a sleeping PC, or a job whose bytes took long to fetch, is asked about again.
* Several reports of one job may come in one request (``read_reports``); the inbox takes all of them or none
  (pc_helper_report_store). The answer to one that does not end the job says as well whether the job was
  stopped meanwhile, so a stop that came between the take and the start reaches the helper with its first word.

What the helper has to do is written down in PADIEM_PC_HELPER_DIRECT_9124.md, section 27.
"""
from __future__ import annotations

import logging

#: Seconds, by the helper's own clock from when it sent the ask: the two in which a waiting ask is still
#: given a job itself (pc_helper_waiting) and room for the answer's way back.
STOP_GOOD_FOR = 5


async def stop_state(history, dispatch_id) -> dict:
    """``{"cancelled": True | False}`` when the queue is sure, else nothing."""
    try:
        cancelled = await history.oracle_mesh_dispatch_cancellation(dispatch_id=dispatch_id, active_only=True)
    except Exception as exc:
        logging.getLogger(__name__).warning("pc_helper_one_trip=stop_unread error=%s", type(exc).__name__)
        return {}
    return {"cancelled": cancelled} if type(cancelled) is bool else {}


async def one_trip_word(history, dispatch_id) -> dict:
    """What a job carries for a helper that knows this."""
    return {"good_for": STOP_GOOD_FOR, **await stop_state(history, dispatch_id)}
