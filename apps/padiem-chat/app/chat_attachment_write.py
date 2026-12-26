"""Serialize local attachment cache replacement with deletion across workers."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from pathlib import Path

from .chat_attachment_links import ATTACHMENT_ROOT
from .local_bootstrap import ProcessFileLock


@contextmanager
def attachment_lock(root: Path):
    # A fresh descriptor per operation, one stable hidden file per bucket.
    lock = ProcessFileLock(root / ".r2-attachment.lock")
    lock.acquire(wait=True)
    try:
        yield
    finally:
        lock.release()


def delete_lock(root: Path, key: str):
    if key.startswith(ATTACHMENT_ROOT + "/") and key.endswith(("/body", "/meta.json")):
        return attachment_lock(root)
    return nullcontext()


def body_key(meta_key: str) -> str:
    if not meta_key.startswith(ATTACHMENT_ROOT + "/") or not meta_key.endswith("/meta.json"):
        raise ValueError("expected an attachment metadata key")
    return meta_key.removesuffix("/meta.json") + "/body"
