"""Keep parsed binary text private and on the upload's existing delete path.

The resumable store has two keys. Its body is immutable and may be needed as
an exact original. Keep a versioned rendering of the extracted *data* (not a
system prompt) in the private JSON object. No third orphan, public metadata
field, per-worker memory or second parser. Plain text already lives in body.
"""
from __future__ import annotations

import json
import logging

from . import documents
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)
_RENDERED = "private_document_text_v1"


def upload_metadata(meta):
    return {key: value for key, value in meta.items() if key != _RENDERED}


def rendered_text(meta):
    saved = meta.get(_RENDERED)
    if not isinstance(saved, dict) or not meta.get("sha256") or saved.get("source") != meta["sha256"]:
        return None
    text = saved.get("text")
    return text if isinstance(text, str) and text.strip() else None


async def body_present(bucket, base):
    """Do not download an original just to verify that it still exists."""
    from .tus_chat_attachment import _awaitable

    key = base + "/body"
    listing = await _awaitable(bucket.list({"prefix": key}))
    return any(item.key == key for item in listing.objects)


async def remember_text(store, base, meta, parsed):
    """Called only after the trusted binary reader succeeded, never for inline data."""

    try:
        if not meta.get("sha256") or rendered_text(meta) is not None:
            return
        # A plain put could recreate purged metadata even if its reply is lost.
        replace = getattr(store.r2_bucket, "replace_attachment_meta", None)
        if not callable(replace):
            return
        text = documents._render_document_body(parsed)
        if len(text.encode("utf-8")) > documents.MAX_ATTACHMENTS_CONTEXT_TOTAL_BYTES:
            return
        cache = {"source": meta["sha256"], "text": text}
        payload = json.dumps({**meta, _RENDERED: cache}, ensure_ascii=False).encode("utf-8")
        await store._put_bytes(base + "/meta.json", payload, "application/json", replace)
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_attachment_text", stage="remember", exc=exc)
