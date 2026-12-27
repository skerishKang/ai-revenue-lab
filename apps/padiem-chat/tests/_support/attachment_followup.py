"""Local, owner-linked attachment turns through the queue-backed history store."""
import asyncio
import json
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from _support.turn_save import (
    ANSWER, OWNER, QUESTION, ScriptedModel, body, chat_app, last_sse, open_store, post, sign_in,
)
from app import file_lane
from app.chat_attachment_links import record_attachment
from app.local_r2 import ThreadedLocalDiskR2
from app.tus_chat_attachment import ChatAttachmentStore

CHAT = "/api/chat"
STREAM = "/api/chat/stream"
FOLLOWUP = "그 문서의 3쪽은?"


class Capture(ScriptedModel):
    def __init__(self):
        super().__init__()
        self.contexts = []
        self.images = []
        self.messages = []

    def capture(self, messages, kwargs):
        self.messages.append(messages)
        self.contexts.append(kwargs.get("additional_system_context") or "")
        self.images.append(kwargs.get("attachments") or ())
        self.turns.append([ANSWER, "done"])

    async def complete(self, messages, **kwargs):
        self.capture(messages, kwargs)
        return await super().complete(messages, **kwargs)

    async def stream_text_auto(self, messages, **kwargs):
        self.capture(messages, kwargs)
        async for item in super().stream_text_auto(messages, **kwargs):
            yield item


@pytest.fixture
def world(monkeypatch, tmp_path):
    sign_in(monkeypatch)
    monkeypatch.setattr(file_lane, "auth_ready", lambda request: True)
    monkeypatch.setattr(file_lane, "current_user_id", lambda request: OWNER)
    store, db = open_store(queue_host=True)
    db.execute(
        "INSERT INTO users (id, auth_provider, provider_subject, email, created_at, updated_at) "
        "VALUES (?, 'google', ?, 'test@example.test', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
        (OWNER, uuid4().hex),
    )
    model = Capture()
    app = chat_app(store, model)
    bucket = ThreadedLocalDiskR2(tmp_path / "objects")
    store._inner.full_context_bucket = bucket
    files = ChatAttachmentStore(bucket)
    app.state.chat_attachment_store = files
    app.state.file_lane_client = None
    try:
        yield SimpleNamespace(app=app, model=model, store=store, db=db, root=tmp_path,
                              bucket=bucket, files=files)
    finally:
        db.close()


async def upload(world, data, name="sample.txt", media="text/plain", owner=OWNER):
    source = world.root / uuid4().hex
    source.write_bytes(data)
    meta = await world.files.save(user_id=owner, name=name, media_type=media, source_path=source)
    assert await record_attachment(world.store.db, attachment_id=meta["attachment_id"],
                                   user_id=owner, size_bytes=meta["size_bytes"])
    return {"type": "file", "file_id": meta["attachment_id"]}


async def ask(world, path, cid=None, text=FOLLOWUP, **extra):
    status, response = await asyncio.wait_for(post(
        world.app, path, body(cid, text, **extra), headers=[(b"x-padiem-card-form", b"content")]), timeout=10)
    assert status == 200
    if path == STREAM:
        event, result = last_sse(response)
        assert event == "done"
    else:
        result = json.loads(response)
    return result


async def first(world, *refs, **extra):
    result = await ask(world, CHAT, text=QUESTION, attachments=list(refs), **extra)
    cid = result["conversation_id"]
    links = world.db.execute(
        "SELECT attachment_id FROM chat_attachment_links WHERE conversation_id=? AND user_id=?",
        (cid, OWNER),
    )
    assert {row[0] for row in links} == {ref["file_id"] for ref in refs}
    return cid


def three_pages(marker):
    writer = PdfWriter()
    font = writer._add_object(DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    }))
    for value in (uuid4().hex, uuid4().hex, marker):
        page = writer.add_blank_page(width=320, height=180)
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 10 Tf 12 90 Td ({value}) Tj ET".encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()
