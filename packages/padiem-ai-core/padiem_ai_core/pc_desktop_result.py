"""A PC helper's answer to one screen step, opened for whoever stores it: the executor or the Chat host.

The helper answers with one frame on standard output: four bytes of header length, a UTF-8 JSON header
and, for a look at the screen, the JPEG. Its ``result`` holds the words the result route already knows for
the Mesh executor's own screen steps. What arrives here is checked against closed lists and rebuilt; a
frame that does not hold together, or none at all, is "nobody knows whether it was done" (``timed_out``)
and never "not done". Nothing of an answer is logged.
"""
from __future__ import annotations

import hashlib
import json
import re

from .pc_file_result import HelperOutcome

__all__ = ["PICTURE_MEDIA", "blob_payload", "helper_desktop_outcome"]

PICTURE_MEDIA = "image/jpeg"
_ENDS = frozenset({"captured", "acted", "not_executed", "timed_out", "desktop_unavailable", "output_too_large"})
#: The helper's own short words about a step: plain ASCII, on one line.
_NOTE = re.compile(r"[ -~]+")
_JPEG = b"\xff\xd8\xff"


def _opened(frame):
    """(termination, note, picture) of a frame that holds together, else None."""
    size = int.from_bytes(frame[:4], "big")  # tier-limit-keep: 3 받는 쪽 한계 - 답 묶음 앞 4바이트는 머리말 길이다
    try:
        header = json.loads(frame[4:4 + size].decode("utf-8"))  # tier-limit-keep: 3 받는 쪽 한계 - 답 묶음 앞 4바이트는 머리말 길이다
    except ValueError:
        return None
    result = header.get("result") if type(header) is dict else None
    if type(result) is not dict:
        return None
    end, note, picture = result.get("termination"), result.get("content_utf8"), frame[4 + size:]
    if (not isinstance(end, str) or end not in _ENDS or not isinstance(note, str) or not _NOTE.fullmatch(note)
            or (end == "captured") != picture.startswith(_JPEG) or (picture and end != "captured")
            or result.get("content_sha256") != hashlib.sha256(picture or note.encode("ascii")).hexdigest()):
        return None
    return end, note, picture


def helper_desktop_outcome(job: dict, stdout: bytes) -> HelperOutcome:
    if job["status"] == "cancelled":
        # The helper says this word only for a step it did not begin.
        opened = ("not_executed", "stopped", b"")
    else:
        opened = (_opened(stdout) if job["status"] == "ok" else None) or ("timed_out", "answer_unreadable", b"")
    end, note, picture = opened
    return HelperOutcome("desktop", end, None, picture, note=note)


def blob_payload(dispatch, outcome, *, note: str, media: str) -> dict:
    """The result's fields when its bytes travel beside them: a screen's picture, a document's file.

    The digest is the bytes' own when there are any, else the note's.
    """
    body = bytes(outcome.body)
    pinned = body or note.encode("utf-8")
    digest = hashlib.sha256(pinned).hexdigest()
    payload = {
        "dispatch_id": dispatch.dispatch_id, "nonce": dispatch.nonce, "node_ref": dispatch.node_ref,
        "termination": outcome.termination, "exit_code": outcome.exit_code,
        "content_utf8": note, "content_sha256": digest, "content_bytes": len(pinned),
    }
    if body:
        payload.update(content_blob_sha256=digest, content_blob_bytes=len(body), content_blob_media_type=media)
    return payload
