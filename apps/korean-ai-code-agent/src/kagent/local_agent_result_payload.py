"""The result payload for the UTF-8 result wire (#39).

A command's output is what the PC printed, and the PC may print CP949 or broken
bytes. Those bytes are shown as U+FFFD and the result is still sent, marked with
output_encoding_lossy and the original byte count. A read is the file's own
bytes: they are never altered, so no payload is built for them.
"""
from __future__ import annotations

import hashlib


def result_payload(dispatch, outcome) -> dict | None:
    """Return the result payload, or None for a read whose bytes are not UTF-8."""
    body = outcome.body
    try:
        text = body.decode("utf-8") if body else ""
        lossy = False
    except UnicodeDecodeError:
        if dispatch.kind != "command":
            return None
        text = body.decode("utf-8", errors="replace")
        lossy = True
    submitted = text.encode("utf-8")
    payload = {
        "dispatch_id": dispatch.dispatch_id,
        "nonce": dispatch.nonce,
        "node_ref": dispatch.node_ref,
        "termination": outcome.termination,
        "exit_code": outcome.exit_code,
        "content_utf8": text,
        "content_sha256": hashlib.sha256(submitted).hexdigest(),
        "content_bytes": len(submitted),
    }
    if lossy:
        payload["output_encoding_lossy"] = True
        payload["output_original_bytes"] = len(body)
    return payload
