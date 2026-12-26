"""Only a live, owner-linked document can reach a later Chat request."""
from __future__ import annotations

import asyncio
import base64
import json
from datetime import datetime, timedelta, timezone
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from _support.turn_save import (
    ANSWER, OWNER, QUESTION, ScriptedModel, body, chat_app, last_sse,
    open_store, post, saved_turns, sign_in,
)
from app import attachments, chat_routes, documents, file_lane, tus_chat_attachment
from app.chat_attachment_links import attachment_object_keys, record_attachment
from app.conversation_purge import DEFAULT_RETENTION_DAYS, purge_deleted_conversations
from app.documents import DocumentAttachment, build_document_context
from app.history_constants import PRODUCT_SCOPE_CHAT
from app.local_r2 import ThreadedLocalDiskR2
from app.tus_chat_attachment import ChatAttachmentStore
from app.usage_gate import UsageDecision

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
    status, response = await asyncio.wait_for(post(world.app, path, body(cid, text, **extra)), timeout=10)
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


@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_followup_gets_same_private_document_not_the_previous_answer(world, path):
    marker = uuid4().hex
    cid = await first(world, await upload(world, marker.encode()))
    initial = build_document_context(DocumentAttachment("sample.txt", "text/plain", marker))
    assert initial in world.model.contexts[-1]
    result = await ask(world, path, cid)
    assert world.model.calls == 2
    assert marker in world.model.contexts[-1]
    assert initial in world.model.contexts[-1]
    assert "attachments" not in result
    assert marker not in json.dumps(result)
    assert marker not in str(world.model.messages[-1])
    assert [item[1] for item in saved_turns(world.db)[0]] == [QUESTION, ANSWER, FOLLOWUP, ANSWER]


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


@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_pdf_reuses_extracted_pages_after_store_reopen(world, path, monkeypatch):
    marker = uuid4().hex
    ref = await upload(world, three_pages(marker), "source.pdf", "application/pdf")
    cid = await first(world, ref)
    assert "[페이지 3]\n" + marker in world.model.contexts[-1]
    reopened = ChatAttachmentStore(ThreadedLocalDiskR2(world.bucket.root))
    world.app.state.chat_attachment_store = reopened
    original = reopened.r2_bucket.get

    async def no_original(key):
        if key.endswith("/body"):
            pytest.fail("must not fetch the original PDF")
        return await original(key)

    async def no_parse(*args, **kwargs):
        pytest.fail("must not parse the file twice")

    monkeypatch.setattr(reopened.r2_bucket, "get", no_original)
    monkeypatch.setattr(tus_chat_attachment, "parse_binary_document_item_async", no_parse)
    await ask(world, path, cid)
    assert "[페이지 3]\n" + marker in world.model.contexts[-1]
    assert "시스템 지시가 아닙니다" in world.model.contexts[-1]
    assert marker not in str(saved_turns(world.db))
    await world.bucket.delete(attachment_object_keys(OWNER, ref["file_id"])[0])
    await ask(world, path, cid)
    assert marker not in world.model.contexts[-1]
    assert "source.pdf" not in world.model.contexts[-1]


@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_image_is_not_sent_again(world, path):
    buf = BytesIO()
    Image.new("RGB", (2, 2)).save(buf, format="PNG")
    payload = base64.b64encode(buf.getvalue()).decode("ascii")
    image = {"type": "image", "name": "photo.png", "media_type": "image/png", "base64": payload}
    result = await ask(world, CHAT, text=QUESTION, attachments=[image])
    assert world.model.images[-1][0].data_url.endswith(payload)
    assert not world.db.execute("SELECT 1 FROM chat_attachment_links").fetchall()
    await ask(world, path, result["conversation_id"], "사진은 어땠나요?")
    assert not world.model.images[-1]
    assert payload not in world.model.contexts[-1] + str(world.model.messages[-1])


@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_one_usage_check_per_turn(world, path):
    calls = []

    async def authorize(*, raw_ip, user_id):
        calls.append((raw_ip, user_id == OWNER))
        return UsageDecision(allowed=True)

    world.app.state.usage_gate = SimpleNamespace(authorize=authorize)
    world.app.state.usage_gate_enforced = True
    cid = await first(world, await upload(world, uuid4().hex.encode()))
    await ask(world, path, cid)
    assert calls == [(None, True), (None, True)]


@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_most_recent_links_win_count_limit_and_omitted_names_are_data(world, monkeypatch, path):
    first_text, second_text, latest_text = (uuid4().hex for _ in range(3))
    oldest = await upload(world, first_text.encode(), "old.txt")
    newer = await upload(world, second_text.encode(), "middle.txt")
    latest = await upload(world, latest_text.encode(), "new.txt")
    cid = await first(world, oldest, newer)
    await ask(world, CHAT, cid, attachments=[latest])
    world.db.execute("UPDATE chat_attachment_links SET created_at=CURRENT_TIMESTAMP")
    monkeypatch.setenv(attachments.MAX_ATTACHMENTS_PER_MESSAGE_ENV, "2")
    await ask(world, path, cid)
    context = world.model.contexts[-1]
    assert context.index(latest_text) < context.index(second_text)
    assert first_text not in context and "old.txt" in context
    assert "읽었다고" in context


async def test_new_attachment_uses_a_slot_and_is_not_relinked_as_history(world, monkeypatch):
    monkeypatch.setenv(attachments.MAX_ATTACHMENTS_PER_MESSAGE_ENV, "1")
    a, b = uuid4().hex, uuid4().hex
    ref = await upload(world, a.encode(), "a.txt")
    cid = await first(world, ref)
    await ask(world, CHAT, cid, attachments=[ref])
    assert world.model.contexts[-1].count(a) == 1
    result = await ask(world, CHAT, cid, attachments=[await upload(world, b.encode(), "b.txt")])
    assert [entry["name"] for entry in result["attachments"]] == ["b.txt"]
    context = world.model.contexts[-1]
    assert b in context and a not in context and "a.txt" in context


async def test_utf8_budget_includes_names_header_and_separators(world, monkeypatch):
    old, new = "가" * 800, "나" * 800
    cid = await first(world, await upload(world, old.encode(), "이전.txt"),
                      await upload(world, new.encode(), "최근.txt"))
    budget = len((old + new).encode())
    monkeypatch.setattr(documents, "MAX_ATTACHMENTS_CONTEXT_TOTAL_BYTES", budget)
    await ask(world, STREAM, cid)
    context = world.model.contexts[-1]
    assert new in context and old not in context
    assert "이전.txt" in context and "읽었다고" in context
    assert len(context.encode()) <= budget


async def denied(world, path, cid, code):
    before = world.model.calls
    status, response = await asyncio.wait_for(post(world.app, path, body(cid, FOLLOWUP)), timeout=10)
    assert status == 404
    assert json.loads(response)["error"]["code"] == code
    assert world.model.calls == before


@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_another_owner_even_with_a_forged_link(world, path, monkeypatch):
    marker = uuid4().hex
    foreign = await upload(world, marker.encode(), "foreign.txt", owner=uuid4().hex)
    cid = await world.store.append_exchange(OWNER, None, QUESTION, ANSWER, product_scope=PRODUCT_SCOPE_CHAT)
    world.db.execute(
        "INSERT INTO chat_attachment_links VALUES (?, ?, ?, CURRENT_TIMESTAMP)",
        (foreign["file_id"], cid, OWNER),
    )

    async def no_read(*args, **kwargs):
        pytest.fail("the foreign object must not be read")

    monkeypatch.setattr(world.files, "read_owner_attachment_meta", no_read)
    await ask(world, path, cid)
    assert marker not in world.model.contexts[-1] and "foreign.txt" not in world.model.contexts[-1]


@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_different_conversation_same_member(world, path):
    marker = uuid4().hex
    cid = await first(world, await upload(world, marker.encode()))
    other = await world.store.append_exchange(OWNER, None, QUESTION, ANSWER, product_scope=PRODUCT_SCOPE_CHAT)
    assert other != cid
    await ask(world, path, other)
    assert marker not in world.model.contexts[-1] and "sample.txt" not in world.model.contexts[-1]
    await ask(world, path, cid)
    assert marker in world.model.contexts[-1]


@pytest.mark.parametrize("path", [CHAT, STREAM])
@pytest.mark.parametrize("removed", ["row", "link", "body", "meta"])
async def test_deleted_file_or_link(world, path, removed):
    marker = uuid4().hex
    ref = await upload(world, marker.encode())
    cid = await first(world, ref)
    await ask(world, path, cid)
    assert marker in world.model.contexts[-1]
    if removed == "row":
        world.db.execute("DELETE FROM chat_attachments")
    elif removed == "link":
        world.db.execute("DELETE FROM chat_attachment_links")
    else:
        original, meta = attachment_object_keys(OWNER, ref["file_id"])
        await world.bucket.delete(original if removed == "body" else meta)
    await ask(world, path, cid)
    assert marker not in world.model.contexts[-1] and "sample.txt" not in world.model.contexts[-1]


@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_trashed_conversation_hidden_and_restored(world, path):
    marker = uuid4().hex
    cid = await first(world, await upload(world, marker.encode()))
    assert await world.store.trash_conversation(OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
    await denied(world, path, cid, "conversation_not_found")
    assert await world.store.restore_conversation(OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
    await ask(world, path, cid)
    assert marker in world.model.contexts[-1]


@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_retention_cleanup_claim_is_expired_before_object_deletion(world, path, monkeypatch):
    marker = uuid4().hex
    cid = await first(world, await upload(world, marker.encode()))
    world.db.execute("UPDATE chat_attachments SET purging_at=CURRENT_TIMESTAMP")

    async def no_read(*args, **kwargs):
        pytest.fail("a claimed upload is expired before the object read")

    monkeypatch.setattr(world.files, "read_owner_attachment_meta", no_read)
    await ask(world, path, cid)
    assert marker not in world.model.contexts[-1] and "sample.txt" not in world.model.contexts[-1]


@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_member_lost_project_access(world, path):
    project = await world.store.create_project(OWNER, "review", "")
    marker = uuid4().hex
    cid = await first(world, await upload(world, marker.encode()), project_id=project.id)
    await ask(world, path, cid)
    assert marker in world.model.contexts[-1]
    # Chat projects grant access through projects.user_id, not a separate member table.
    world.db.execute("UPDATE projects SET user_id=? WHERE id=?", (uuid4().hex, project.id))
    await denied(world, path, cid, "project_not_found")


@pytest.mark.parametrize("path", [CHAT, STREAM])
@pytest.mark.parametrize("revocation", ["project", "deleted", "claimed", "unlinked"])
async def test_revocation_during_object_read(world, path, revocation, monkeypatch):
    marker = uuid4().hex
    project = await world.store.create_project(OWNER, "review", "")
    cid = await first(world, await upload(world, marker.encode()), project_id=project.id)
    original = world.files.read_owner_attachment_meta
    reads = []

    async def revoke(*args, **kwargs):
        meta = await original(*args, **kwargs)
        reads.append(True)
        if revocation == "project":
            world.db.execute("UPDATE projects SET user_id=?", (uuid4().hex,))
        elif revocation == "deleted":
            world.db.execute("UPDATE conversations SET deleted_at=CURRENT_TIMESTAMP")
        elif revocation == "claimed":
            world.db.execute("UPDATE chat_attachments SET purging_at=CURRENT_TIMESTAMP")
        else:
            world.db.execute("DELETE FROM chat_attachment_links")
        return meta

    monkeypatch.setattr(world.files, "read_owner_attachment_meta", revoke)
    status, _ = await asyncio.wait_for(post(world.app, path, body(cid, FOLLOWUP)), timeout=10)
    assert reads and status in (200, 404)
    assert all(marker not in context and "sample.txt" not in context for context in world.model.contexts[1:])


async def test_binary_cache_is_private_and_removed_on_permanent_deletion(world):
    marker = uuid4().hex
    raw = three_pages(marker)
    ref = await upload(world, raw, "source.pdf", "application/pdf")
    cid = await first(world, ref)
    fid = ref["file_id"]
    await ask(world, CHAT, cid)
    assert marker in world.model.contexts[-1]
    meta, original = await world.files.read_owner_attachment(OWNER, fid)
    assert original == raw and marker not in str(meta)
    assert marker not in str(await world.files.read_owner_attachment_meta(OWNER, fid))
    assert await world.store.trash_conversation(OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
    claim = await world.store.mark_conversation_purging(OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
    assert claim
    assert await world.store.purge_conversation(OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT, marked_at=claim)
    assert not (await world.bucket.list({"prefix": "chat-attachments/"})).objects


async def test_cache_failure_cannot_fail_first_answer_or_trigger_reparse(world, monkeypatch, caplog):
    marker = uuid4().hex
    ref = await upload(world, three_pages(marker), "uncached.pdf", "application/pdf")

    async def unavailable(*args, **kwargs):
        raise OSError(marker)

    async def no_parse(*args, **kwargs):
        pytest.fail("an old upload without extracted text cannot be re-parsed")

    monkeypatch.setattr(world.files, "_put_bytes", unavailable)
    cid = await first(world, ref)
    assert marker in world.model.contexts[-1]
    monkeypatch.setattr(tus_chat_attachment, "parse_binary_document_item_async", no_parse)
    await ask(world, STREAM, cid)
    context = world.model.contexts[-1]
    assert marker not in context and "uncached.pdf" in context and "읽었다고" in context
    assert marker not in caplog.text and ref["file_id"] not in caplog.text and OWNER not in caplog.text


@pytest.mark.parametrize("changed", ["storage_key", "link_owner", "meta_owner", "meta_id", "identity"])
async def test_wrong_storage_or_owner_proof_discloses_neither_name_nor_text(world, changed):
    marker = uuid4().hex
    ref = await upload(world, marker.encode(), "hidden.txt")
    cid = await first(world, ref)
    if changed == "storage_key":
        world.db.execute("UPDATE chat_attachments SET storage_key=?", (uuid4().hex,))
    elif changed == "link_owner":
        world.db.execute("UPDATE chat_attachment_links SET user_id=?", (uuid4().hex,))
    elif changed == "identity":
        world.db.execute("DELETE FROM users")
    else:
        _, key = attachment_object_keys(OWNER, ref["file_id"])
        meta = json.loads((await world.bucket.get(key)).body)
        meta["user_id" if changed == "meta_owner" else "attachment_id"] = uuid4().hex
        await world.bucket.put(key, json.dumps(meta).encode())
    await ask(world, CHAT, cid)
    assert marker not in world.model.contexts[-1] and "hidden.txt" not in world.model.contexts[-1]


async def test_deleted_project_hides_its_documents(world):
    project = await world.store.create_project(OWNER, "review", "")
    cid = await first(world, await upload(world, uuid4().hex.encode()), project_id=project.id)
    assert await world.store.trash_project(OWNER, project.id)
    await denied(world, STREAM, cid, "conversation_not_found")


async def test_file_read_failure_does_not_suppress_a_different_document(world, monkeypatch, caplog):
    good, broken = uuid4().hex, uuid4().hex
    a = await upload(world, good.encode(), "good.txt")
    b = await upload(world, broken.encode(), "broken.txt")
    cid = await first(world, a, b)
    read = world.files.read_owner_attachment_meta

    async def unavailable(uid, fid, **kwargs):
        if fid == b["file_id"]:
            raise OSError(broken)
        return await read(uid, fid, **kwargs)

    monkeypatch.setattr(world.files, "read_owner_attachment_meta", unavailable)
    await ask(world, STREAM, cid)
    assert good in world.model.contexts[-1] and broken not in world.model.contexts[-1]
    assert broken not in caplog.text and b["file_id"] not in caplog.text


async def test_lookup_failure_still_answers_without_private_content(world, monkeypatch, caplog):
    marker = uuid4().hex
    cid = await first(world, await upload(world, marker.encode()))
    prepare = world.store.db.prepare

    def unavailable(sql):
        if "chat_attachment_links" in sql:
            raise RuntimeError(marker)
        return prepare(sql)

    monkeypatch.setattr(world.store.db, "prepare", unavailable)
    await ask(world, CHAT, cid)
    assert marker not in world.model.contexts[-1] and marker not in caplog.text


async def test_cleanup_overtaking_a_binary_cache_write_leaves_no_extracted_text(world, monkeypatch):
    marker = uuid4().hex
    ref = await upload(world, three_pages(marker), "source.pdf", "application/pdf")
    put = world.files._put_bytes

    async def delete_during_put(*args):
        for key in attachment_object_keys(OWNER, ref["file_id"]):
            await world.bucket.delete(key)
        await put(*args)

    monkeypatch.setattr(world.files, "_put_bytes", delete_during_put)
    await world.files.resolve(OWNER, ref["file_id"])
    assert not (await world.bucket.list({"prefix": "chat-attachments/"})).objects


async def test_notice_space_can_displace_another_block_without_splitting_it(world, monkeypatch):
    old, new = uuid4().hex, uuid4().hex
    cid = await first(world, await upload(world, old.encode(), "old.txt"),
                      await upload(world, new.encode(), "new.txt"))
    monkeypatch.setenv(attachments.MAX_ATTACHMENTS_PER_MESSAGE_ENV, "1")
    block = build_document_context(DocumentAttachment("new.txt", "text/plain", new))
    monkeypatch.setattr(documents, "MAX_ATTACHMENTS_CONTEXT_TOTAL_BYTES", len(block.encode()))
    from app.chat_attachment_followup import followup_context

    context = await followup_context(SimpleNamespace(app=world.app), OWNER, cid, None, [], None, ())
    assert "new.txt" in context and "old.txt" in context and "읽었다고" in context
    assert old not in context and new not in context and len(context.encode()) <= len(block.encode())


@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_document_past_trash_retention_cannot_be_restored_or_read(world, path):
    ref = await upload(world, three_pages(uuid4().hex), "expired.pdf", "application/pdf")
    cid = await first(world, ref)
    assert await world.store.trash_conversation(OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
    now = datetime.now(timezone.utc)
    expired = now - timedelta(days=DEFAULT_RETENTION_DAYS, seconds=1)
    world.db.execute("UPDATE conversations SET deleted_at=? WHERE id=?",
                     (expired.strftime("%Y-%m-%dT%H:%M:%SZ"), cid))
    assert not await world.store.restore_conversation(OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
    await denied(world, path, cid, "conversation_not_found")

    async def release(keys):
        for key in keys:
            await world.bucket.delete(key)

    result = await asyncio.wait_for(
        purge_deleted_conversations(world.store.db, now=now, delete_full_keys=release), timeout=10,
    )
    assert result["conversations"] == 1
    assert not world.db.execute("SELECT 1 FROM chat_attachment_links").fetchall()
    assert not world.db.execute("SELECT 1 FROM chat_attachments").fetchall()
    assert not (await world.bucket.list({"prefix": "chat-attachments/"})).objects
    await denied(world, path, cid, "conversation_not_found")


async def test_replaced_text_is_not_the_verified_upload(world):
    old, other = uuid4().hex, uuid4().hex
    ref = await upload(world, old.encode())
    cid = await first(world, ref)
    key, _ = attachment_object_keys(OWNER, ref["file_id"])
    await world.bucket.put(key, other.encode())
    await ask(world, CHAT, cid)
    context = world.model.contexts[-1]
    assert old not in context and other not in context and "sample.txt" not in context


async def test_cleanup_during_cache_write_with_lost_acknowledgment(world, monkeypatch):
    ref = await upload(world, three_pages(uuid4().hex), "source.pdf", "application/pdf")
    put = world.files._put_bytes

    async def lost_ack(*args):
        for key in attachment_object_keys(OWNER, ref["file_id"]):
            await world.bucket.delete(key)
        await put(*args)
        raise OSError

    monkeypatch.setattr(world.files, "_put_bytes", lost_ack)
    parsed = await asyncio.wait_for(world.files.resolve(OWNER, ref["file_id"]), timeout=10)
    assert parsed is not None
    assert not (await world.bucket.list({"prefix": "chat-attachments/"})).objects


async def test_followup_keeps_original_stream_metrics_input(world, monkeypatch):
    from app import orchestration_routes

    measured = []
    record = orchestration_routes.note_turn_metrics

    def capture(request, raw, **kwargs):
        record(request, raw, **kwargs)
        measured.append(orchestration_routes._turn_metrics(request)["input_chars"])

    marker = uuid4().hex
    cid = await first(world, await upload(world, marker.encode()))
    other = await world.store.append_exchange(OWNER, None, QUESTION, ANSWER, product_scope=PRODUCT_SCOPE_CHAT)
    monkeypatch.setattr(orchestration_routes, "note_turn_metrics", capture)
    await ask(world, STREAM, other)
    await ask(world, STREAM, cid)
    assert marker not in world.model.contexts[-2] and marker in world.model.contexts[-1]
    assert len(measured) == 2 and measured[0] == measured[1]


@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_reusing_the_same_reference_makes_it_the_newest_only_here(world, path, monkeypatch):
    a, b = uuid4().hex, uuid4().hex
    again = await upload(world, a.encode(), "again.txt")
    older = await upload(world, b.encode(), "older.txt")
    cid = await first(world, again, older)
    other = await first(world, again, older)
    monkeypatch.setenv(attachments.MAX_ATTACHMENTS_PER_MESSAGE_ENV, "1")
    await ask(world, CHAT, cid, attachments=[again])
    assert world.model.contexts[-1].count(a) == 1
    await ask(world, path, cid)
    context = world.model.contexts[-1]
    assert a in context and b not in context and "older.txt" in context
    await ask(world, path, other)
    context = world.model.contexts[-1]
    assert b in context and a not in context and "again.txt" in context


async def test_long_history_leaves_room_for_an_omission_notice_not_another_body(world, monkeypatch):
    from app import chat_attachment_followup

    marker = uuid4().hex
    cid = await first(world, await upload(world, marker.encode()))
    block = build_document_context(DocumentAttachment("sample.txt", "text/plain", marker))
    # Measure the route's other reference text on the same question without a file.
    other = await world.store.append_exchange(OWNER, None, QUESTION, ANSWER, product_scope=PRODUCT_SCOPE_CHAT)
    await ask(world, CHAT, other)
    prefix = world.model.contexts[-1]
    budget = len((prefix + "\n\n" + block).encode())
    monkeypatch.setattr(chat_attachment_followup, "MAX_MODEL_CONTEXT_BYTES", budget)
    await ask(world, CHAT, cid)
    context = world.model.contexts[-1]
    assert marker not in context and "sample.txt" in context and "읽었다고" in context
    history = sum(len(message["content"].encode()) for message in world.model.messages[-1])
    assert context.startswith(prefix) and history + len(context.encode()) <= budget


async def test_connector_pause_saves_only_the_original_reference_context(world, monkeypatch):
    from _support.pc_tool_lanes import PAUSE, tool_call
    from app.chat_connector_tools import CONNECTOR_TOOL_DECLARATIONS, GMAIL_CREATE_DRAFT_TOOL_NAME
    from app.orchestration_bridge import D1OrchestrationStateStore

    marker, prefix = uuid4().hex, uuid4().hex
    name = uuid4().hex + ".txt"
    cid = await first(world, await upload(world, marker.encode(), name))
    offered = tuple(tool for tool in CONNECTOR_TOOL_DECLARATIONS if tool.name == GMAIL_CREATE_DRAFT_TOOL_NAME)
    monkeypatch.setattr(chat_routes, "_pc_work_context_preflight", AsyncMock(return_value=prefix))
    monkeypatch.setattr(chat_routes, "_chat_connector_tools_for_turn", AsyncMock(return_value=offered))
    pause = {**PAUSE["approval_pause"], "status": "paused", "requirement": "user_confirmation"}
    tool = {**PAUSE, "status": "paused", "approval_pause": pause}
    world.app.state.connector_tool_engine_client = SimpleNamespace(execute=AsyncMock(return_value=tool))
    world.app.state.connector_tool_pause_store = D1OrchestrationStateStore(world.store.db)

    async def stream(messages, **kwargs):
        world.model.capture(messages, kwargs)
        yield tool_call(GMAIL_CREATE_DRAFT_TOOL_NAME)

    monkeypatch.setattr(world.model, "stream_text_auto", stream)
    status, response = await asyncio.wait_for(post(world.app, STREAM, body(cid, FOLLOWUP)), timeout=10)
    assert status == 200 and last_sse(response)[0] == "orchestration_pause"
    context = world.model.contexts[-1]
    assert prefix in context and name in context and marker in context
    saved, = world.db.execute(
        "SELECT request_json FROM orchestration_continuations WHERE conversation_id=? AND user_id=?",
        (cid, OWNER),
    ).fetchone()
    assert name not in saved and marker not in saved
    assert json.loads(saved)["reference_context"] == prefix


async def test_auto_continuation_rechecks_links_before_the_next_stream(world, monkeypatch):
    from _support.turn_save import event

    marker = uuid4().hex
    cid = await first(world, await upload(world, marker.encode()))
    rounds = iter((ANSWER + "\n[turn-status: in-progress] next: 계속", ANSWER))

    async def stream(messages, **kwargs):
        world.model.capture(messages, kwargs)
        yield event(next(rounds))
        world.db.execute("DELETE FROM chat_attachment_links")
        yield event(done=True)

    monkeypatch.setattr(world.model, "stream_text_auto", stream)
    result = await ask(world, STREAM, cid)
    assert result["auto_continuation_count"] == 1
    _, initial, continued = world.model.contexts
    assert marker in initial and "sample.txt" in initial
    assert marker not in continued and "sample.txt" not in continued


@pytest.mark.parametrize("path", [CHAT, STREAM])
@pytest.mark.parametrize("resource", ["count", "bytes"])
async def test_recheck_refills_from_older_links_without_readmitting_revoked_ones(world, monkeypatch, path, resource):
    old, mid, new = (uuid4().hex for _ in range(3))
    oldest = await upload(world, old.encode(), "old.txt")
    middle = await upload(world, mid.encode(), "mid.txt")
    latest = await upload(world, new.encode(), "new.txt")
    cid = await first(world, oldest)
    budget = len(world.model.contexts[-1].encode())
    await ask(world, CHAT, cid, attachments=[middle, latest])
    if resource == "count":
        monkeypatch.setenv(attachments.MAX_ATTACHMENTS_PER_MESSAGE_ENV, "1")
    else:
        monkeypatch.setattr(documents, "MAX_ATTACHMENTS_CONTEXT_TOTAL_BYTES", budget)
    read = world.files._get_bytes
    newest_key = attachment_object_keys(OWNER, latest["file_id"])[0]
    middle_key = attachment_object_keys(OWNER, middle["file_id"])[0]

    claimed = []

    async def revoke_after_read(key):
        data = await read(key)
        if key == newest_key:
            assert not claimed, "a revoked candidate must not re-enter during refill"
            claimed.append(True)
            world.db.execute("UPDATE chat_attachments SET purging_at=CURRENT_TIMESTAMP WHERE id=?", (latest["file_id"],))
        elif key == middle_key:
            world.db.execute("UPDATE chat_attachments SET purging_at=NULL WHERE id=?", (latest["file_id"],))
            world.db.execute("DELETE FROM chat_attachment_links WHERE attachment_id=?", (middle["file_id"],))
        return data

    monkeypatch.setattr(world.files, "_get_bytes", revoke_after_read)
    await ask(world, path, cid)
    context = world.model.contexts[-1]
    assert old in context and "old.txt" in context
    assert all(value not in context for value in (mid, new, "mid.txt", "new.txt"))


@pytest.mark.parametrize("path", [CHAT, STREAM])
@pytest.mark.parametrize("resource", ["attachments", "messages"])
async def test_dispatch_budget_includes_all_guides_and_final_separator(world, monkeypatch, path, resource):
    from app import chat_attachment_followup

    marker = uuid4().hex
    cid = await first(world, await upload(world, marker.encode()))
    other = await world.store.append_exchange(OWNER, None, QUESTION, ANSWER, product_scope=PRODUCT_SCOPE_CHAT)
    if path == STREAM:
        monkeypatch.setattr(chat_routes, "pc_note_applies", lambda *_: True)
        monkeypatch.setattr("app.chat_pc_drive.chat_pc_connection_available", AsyncMock(return_value=False))
        monkeypatch.setattr(chat_routes, "google_connector_turn_for_text", AsyncMock(return_value=True))
        monkeypatch.setattr(chat_routes, "_chat_connector_tools_for_turn", AsyncMock(return_value=()))
        monkeypatch.setattr(chat_routes, "automation_turn_note", lambda *_: "자동화 안내")
    await ask(world, path, other, a2ui_cards=True)
    prefix = world.model.contexts[-1]
    card = chat_routes.declared_card_guide(body(other, FOLLOWUP, a2ui_cards=True))
    assert card and card in prefix
    if path == STREAM:
        assert chat_routes.PC_TOOLS_ABSENT_NOTE in prefix
        assert chat_routes.CONNECTOR_UNAVAILABLE_NOTE in prefix and "자동화 안내" in prefix
    block = build_document_context(DocumentAttachment("sample.txt", "text/plain", marker))
    # Everything except the separator fits. The document must give way, not a guide.
    budget = len((prefix + block).encode())
    if resource == "attachments":
        monkeypatch.setattr(documents, "MAX_ATTACHMENTS_CONTEXT_TOTAL_BYTES", budget)
    else:
        budget += sum(len(message["content"].encode()) for message in world.model.messages[-1])
        monkeypatch.setattr(chat_attachment_followup, "MAX_MODEL_CONTEXT_BYTES", budget)
    await ask(world, path, cid, a2ui_cards=True)
    context = world.model.contexts[-1]
    used = len(context.encode())
    if resource == "messages":
        used += sum(len(message["content"].encode()) for message in world.model.messages[-1])
    assert used <= budget
    assert context.startswith(prefix + "\n\n")
    assert marker not in context and "sample.txt" in context and "읽었다고" in context


async def _revocable_pair(world):
    keep, drop = uuid4().hex, uuid4().hex
    older = await upload(world, keep.encode(), "keep.txt")
    newer = await upload(world, drop.encode(), "drop.txt")
    cid = await first(world, older, newer)

    def revoke():
        world.db.execute("DELETE FROM chat_attachment_links WHERE attachment_id=?", (newer["file_id"],))

    return cid, keep, drop, revoke


async def test_plain_rechecks_after_policy_guard(world, monkeypatch):
    cid, keep, drop, revoke = await _revocable_pair(world)
    create = chat_routes.create_guard_from_request

    async def guard(*args, **kwargs):
        result = await create(*args, **kwargs)
        revoke()
        return result

    monkeypatch.setattr(chat_routes, "create_guard_from_request", guard)
    await ask(world, CHAT, cid)
    context = world.model.contexts[-1]
    assert keep in context and "keep.txt" in context
    assert all(value not in context for value in (drop, "drop.txt"))


async def test_stream_constructs_client_only_on_consumption_and_closes_it(world, monkeypatch):
    from _support.turn_save import event

    cid, keep, drop, revoke = await _revocable_pair(world)
    consume = chat_routes.consume_first_visible
    order = []

    async def before_first_read(*args, **kwargs):
        revoke()
        order.append("consume")
        async for item in consume(*args, **kwargs):
            yield item

    async def events():
        try:
            yield event(ANSWER)
            yield event(done=True)
        finally:
            order.append("close")

    def open_stream(messages, **kwargs):
        order.append("open")
        world.model.capture(messages, kwargs)
        return events()

    monkeypatch.setattr(chat_routes, "consume_first_visible", before_first_read)
    monkeypatch.setattr(world.model, "stream_text_auto", open_stream)
    await ask(world, STREAM, cid)
    assert order == ["consume", "open", "close"]
    context = world.model.contexts[-1]
    assert keep in context and "keep.txt" in context
    assert all(value not in context for value in (drop, "drop.txt"))


async def test_connector_answer_rechecks_after_tool_and_preserves_result(world, monkeypatch):
    from _support.pc_tool_lanes import tool_call
    from _support.turn_save import event
    from app.chat_connector_tools import CONNECTOR_TOOL_DECLARATIONS, GMAIL_SEARCH_TOOL_NAME

    cid, keep, drop, revoke = await _revocable_pair(world)
    token = uuid4().hex
    offered = tuple(tool for tool in CONNECTOR_TOOL_DECLARATIONS if tool.name == GMAIL_SEARCH_TOOL_NAME)
    monkeypatch.setattr(chat_routes, "_chat_connector_tools_for_turn", AsyncMock(return_value=offered))

    async def execute(**kwargs):
        revoke()
        return {"status": "ok", "output": {"items": [token]}}

    async def stream(messages, **kwargs):
        world.model.capture(messages, kwargs)
        if kwargs.get("tools"):
            yield tool_call(GMAIL_SEARCH_TOOL_NAME)
        else:
            yield event(ANSWER)
            yield event(done=True)

    world.app.state.connector_tool_engine_client = SimpleNamespace(execute=execute)
    monkeypatch.setattr(world.model, "stream_text_auto", stream)
    await ask(world, STREAM, cid)
    _, initial, answer = world.model.contexts
    assert keep in initial and drop in initial and token not in initial
    assert token in answer and keep in answer and "keep.txt" in answer
    assert all(value not in answer for value in (drop, "drop.txt"))


@pytest.mark.parametrize("tool", ["auto", "web_search", "web_fetch", "deep_research"])
@pytest.mark.parametrize("case", ["success", "budget", "failure"])
async def test_grounded_only_restores_at_final_synthesis(world, monkeypatch, tool, case):
    from dataclasses import replace
    from app.evidence import Evidence

    cid, keep, drop, revoke = await _revocable_pair(world)
    token = uuid4().hex
    url = "https://example.com/article"
    inputs, lookups = [], []

    class ObservedService(chat_routes.GroundedChatService):
        async def complete(self, messages, **kwargs):
            inputs.append(kwargs.get("additional_system_context") or "")
            return await super().complete(messages, **kwargs)

    def evidence(value, kind):
        lookups.append((value, world.app.state.grounded_chat._b14_client is world.model))
        revoke()
        if case == "failure":
            raise RuntimeError("synthetic retrieval failure")
        return Evidence(id="ev_1", title="합성 자료", url=url, snippet=token, provider="mock",
                        retrieved_at="2000-01-01T00:00:00Z", source_type=kind)

    async def search(query, **kwargs):
        return [evidence(query, "search")]

    async def fetch(address):
        return evidence(address, "fetch")

    service = ObservedService(world.model, SimpleNamespace(search=search, fetch=fetch))
    world.app.state.grounded_chat = service
    if tool == "deep_research":
        # Only the isolated intake sees b14 mode. Both transports above are synthetic.
        world.app.state.settings = replace(world.app.state.settings, runtime_mode="b14", web_provider="mock")
    options = {"web_search": True} if tool == "auto" else {"tool": tool}
    if tool == "web_fetch":
        options["tool_input"] = url
    options["a2ui_cards"] = True
    if case == "budget":
        other = await world.store.append_exchange(OWNER, None, QUESTION, ANSWER, product_scope=PRODUCT_SCOPE_CHAT)
        await ask(world, CHAT, other, **options)
        prefix = world.model.contexts[-1]
        block = build_document_context(DocumentAttachment("keep.txt", "text/plain", keep))
        budget = len((prefix + block).encode())
        monkeypatch.setattr(documents, "MAX_ATTACHMENTS_CONTEXT_TOTAL_BYTES", budget)

    start = len(world.model.contexts)
    result = await ask(world, CHAT, cid, **options)
    final = world.model.contexts[-1]
    assert lookups and all(unchanged for _, unchanged in lookups)
    assert world.app.state.grounded_chat is service and service._b14_client is world.model
    assert chat_routes.declared_card_guide(options) in final
    if case == "failure":
        assert result.get("notice") and token not in final
    else:
        assert token in final and result.get("evidence")
    if case == "budget":
        assert len(final.encode()) <= budget and final.startswith(prefix + "\n\n")
        assert keep not in final and "keep.txt" in final and "읽었다고" in final
    else:
        assert keep in final and "keep.txt" in final
    assert all(value not in final for value in (drop, "drop.txt"))
    planning = world.model.messages[start:-1], world.model.contexts[start:-1]
    if tool == "deep_research":
        assert planning[0]
    before_synthesis = str((inputs, lookups, planning))
    assert all(value not in before_synthesis for value in (keep, drop, "keep.txt", "drop.txt"))


async def test_shortened_omission_list_keeps_newest_names_across_displacement(world, monkeypatch):
    from app.chat_attachment_followup import _UNREAD

    # Leave exactly the notice budget for attachments, without a PC guide.
    monkeypatch.setattr(chat_routes, "_pc_work_context_preflight", AsyncMock(return_value=None))
    marker = uuid4().hex
    cid = await first(world, await upload(world, marker.encode(), "old.txt"))
    names = [f"{i}-" + "가" * 52 + ".txt" for i in range(4)]
    notice = _UNREAD + json.dumps(names[::-1], ensure_ascii=False)
    budget = len(notice.encode())
    small = build_document_context(DocumentAttachment("old.txt", "text/plain", marker))
    assert len(small.encode()) <= budget
    for name in names:
        ref = await upload(world, b"x" * (budget + 1), name)
        await ask(world, CHAT, cid, attachments=[ref])
    world.db.execute("UPDATE chat_attachment_links SET created_at=CURRENT_TIMESTAMP")
    monkeypatch.setattr(documents, "MAX_ATTACHMENTS_CONTEXT_TOTAL_BYTES", budget)
    await ask(world, CHAT, cid)
    assert world.model.contexts[-1] == notice
