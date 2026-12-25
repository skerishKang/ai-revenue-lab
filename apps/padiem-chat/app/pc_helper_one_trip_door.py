"""The jobs door's part of saving a PC helper's trips (#9124, one trip).

Only while MESH_QUEUE_PC_HELPER_ONE_TRIP=on in the Chat host as well: a helper that sends
``X-Padiem-Device-One-Trip: 1`` beside the stop opt-in says it reads the stop state from its job and sends
short jobs' reports together, and only then is that said to the queue. Its job then carries
``"one_trip": {"good_for": <seconds>, "cancelled": true | false}``; ``cancelled`` is missing when the queue
could not be sure, and the helper asks for the stop as before. Off, the header is never passed on and the
answer is the one every other helper gets.
"""
from __future__ import annotations

from typing import Any

HELPER_ONE_TRIP_ENV = "MESH_QUEUE_PC_HELPER_ONE_TRIP"
ONE_TRIP_OPT_IN_HEADER = "X-Padiem-Device-One-Trip"


def one_trip_switch_on(env: Any) -> bool:
    return str(env.get(HELPER_ONE_TRIP_ENV, "") or "").strip().lower() == "on"


def one_trip_asked(request: Any) -> bool:
    """Whether this ask says its helper knows both, and this host passes that on."""
    return (request.headers.get(ONE_TRIP_OPT_IN_HEADER) == "1"
            and getattr(request.app.state, "pc_helper_one_trip_enabled", False) is True)


def one_trip_field(job: dict[str, Any]) -> dict[str, Any]:
    """What the job's answer carries of it, only in the shape the helper reads; else nothing."""
    word = job.get("one_trip")
    if (type(word) is not dict or set(word) - {"cancelled"} != {"good_for"}
            or type(word["good_for"]) is not int or word["good_for"] < 1
            or type(word.get("cancelled", False)) is not bool):
        return {}
    return {"one_trip": dict(word)}
