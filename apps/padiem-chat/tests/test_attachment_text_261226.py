"""Deletion must win without a second lookup or a compensating delete."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from threading import Event, get_ident
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.chat_attachment_links import storage_key
from app.chat_attachment_text import remember_text, rendered_text
from app.documents import DocumentAttachment
from app.local_bootstrap import ProcessFileLock
from app.local_r2 import LocalDiskR2, ThreadedLocalDiskR2
from app.tus_chat_attachment import ChatAttachmentStore, _awaitable


async def upload(tmp_path, binding):
    store = ChatAttachmentStore(binding(tmp_path / "bucket"))
    source = tmp_path / "upload"
    source.write_bytes(os.urandom(8))
    parsed = DocumentAttachment("sample.pdf", "application/pdf", uuid4().hex)
    meta = await store.save(user_id=uuid4().hex, name=parsed.name,
                            media_type=parsed.media_type, source_path=source)
    base = storage_key(meta["user_id"], meta["attachment_id"])
    return store, base, meta, parsed


@pytest.mark.parametrize("binding", [LocalDiskR2, ThreadedLocalDiskR2])
@pytest.mark.parametrize("failure", ["list", "delete"])
async def test_deleted_before_write_with_cleanup_unavailable(tmp_path, monkeypatch, binding, failure):
    store, base, meta, parsed = await upload(tmp_path, binding)
    bucket = store.r2_bucket
    peer = binding(bucket.root)
    put = store._put_bytes
    completed = False
    attempted = False

    def unavailable(*args):
        nonlocal attempted
        attempted = True
        raise OSError

    async def delete_first(*args):
        nonlocal completed
        for key in (base + "/body", base + "/meta.json"):
            await _awaitable(peer.delete(key))
        monkeypatch.setattr(bucket, failure, unavailable)
        await put(*args)
        completed = True

    monkeypatch.setattr(store, "_put_bytes", delete_first)
    await remember_text(store, base, meta, parsed)
    assert completed
    assert not (await _awaitable(peer.list())).objects
    assert not attempted


@pytest.mark.parametrize("missing", ["body", "meta.json"])
async def test_one_missing_object_prevents_replacement(tmp_path, missing):
    store, base, meta, parsed = await upload(tmp_path, LocalDiskR2)
    bucket = store.r2_bucket
    bucket.delete(base + "/" + missing)
    await remember_text(store, base, meta, parsed)
    saved = bucket.get(base + "/meta.json")
    if missing == "body":
        assert json.loads(saved.body) == meta
    else:
        assert saved is None


async def test_streaming_without_conditional_replace_skips_cache(tmp_path):
    store, base, meta, parsed = await upload(tmp_path, LocalDiskR2)
    bucket = store.r2_bucket
    legacy = SimpleNamespace(put=bucket.put, put_stream=bucket.put_stream, list=bucket.list,
                             get=bucket.get, delete=bucket.delete)
    await remember_text(ChatAttachmentStore(legacy), base, meta, parsed)
    assert json.loads(bucket.get(base + "/meta.json").body) == meta


@pytest.mark.parametrize("removed", ["body", "meta.json"])
async def test_delete_contends_until_atomic_replace_finishes(tmp_path, monkeypatch, removed):
    store, base, meta, parsed = await upload(tmp_path, ThreadedLocalDiskR2)
    peer = LocalDiskR2(store.r2_bucket.root)
    key = base + "/" + removed
    replacing = Event()
    contended = Event()
    release = Event()
    acquire = ProcessFileLock.acquire
    replace = os.replace
    loop_thread = get_ident()
    writers = []

    def observe(lock, *, wait):
        if replacing.is_set() and not acquire(lock, wait=False):
            contended.set()
            release.set()
        return acquire(lock, wait=wait)

    def pause(source, target):
        writers.append(get_ident())
        replacing.set()
        if not release.wait(5):
            raise TimeoutError
        replace(source, target)

    def delete():
        try:
            if not replacing.wait(5):
                raise TimeoutError
            peer.delete(key)
        finally:
            release.set()

    monkeypatch.setattr(ProcessFileLock, "acquire", observe)
    monkeypatch.setattr(os, "replace", pause)
    await asyncio.gather(asyncio.to_thread(delete), remember_text(store, base, meta, parsed))
    assert contended.is_set()
    assert writers and loop_thread not in writers
    assert peer.get(key) is None
    if removed == "body":
        saved = peer.get(base + "/meta.json")
        assert saved is not None
        assert rendered_text(json.loads(saved.body)) == parsed.text


async def test_delete_failure_reaches_caller(tmp_path, monkeypatch):
    store, base, _, _ = await upload(tmp_path, ThreadedLocalDiskR2)
    bucket = store.r2_bucket
    key = base + "/meta.json"
    with monkeypatch.context() as patch:
        def denied(*args, **kwargs):
            raise PermissionError

        patch.setattr(Path, "unlink", denied)
        with pytest.raises(PermissionError):
            await bucket.delete(key)
    await bucket.delete(key)
    assert await bucket.get(key) is None
