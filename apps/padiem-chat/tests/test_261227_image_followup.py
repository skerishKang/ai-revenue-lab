"""이전 사진 차례의 사실은 남기고 사진 원본은 다시 보내지 않는다."""
from __future__ import annotations

import base64
from types import SimpleNamespace
from uuid import uuid4

import pytest

from _support.attachment_followup import Capture, ask
from _support.turn_save import (
    ANSWER, OWNER, body, chat_app, open_store, post, sign_in,
)
from app import chat_routes, file_lane
from app.chat_turn_markers import (
    IMAGE_TURN_MARKER, SEARCH_EVIDENCE_MARKER, strip_turn_markers,
)
from app.history_constants import PRODUCT_SCOPE_CHAT

CHAT = "/api/chat"
STREAM = "/api/chat/stream"
IMAGE_BYTES = b"\x89PNG\r\n\x1a\nsign"
IMAGE = {
    "type": "image",
    "name": "sign.png",
    "media_type": "image/png",
    "base64": base64.b64encode(IMAGE_BYTES).decode("ascii"),
}
IMAGE_QUESTION = "뭐라고 써 있어?"
IMAGE_FOLLOWUP = "아까 그림에서 몇 시에 닫는다고 했지?"
UNRELATED = "오늘 날씨 어때?"


class RecordingCapture(Capture):
    def __init__(self):
        super().__init__()
        self.requests = []

    def capture(self, messages, kwargs):
        super().capture(messages, kwargs)
        self.requests.append((messages, kwargs))


@pytest.fixture(params=[False, True], ids=["d1", "queue-forwarding"])
def world(request, monkeypatch, tmp_path):
    sign_in(monkeypatch)
    monkeypatch.setattr(file_lane, "auth_ready", lambda request: True)
    monkeypatch.setattr(file_lane, "current_user_id", lambda request: OWNER)
    store, db = open_store(queue_host=request.param)
    db.execute(
        "INSERT INTO users (id, auth_provider, provider_subject, email, created_at, updated_at) "
        "VALUES (?, 'google', ?, 'test@example.test', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
        (OWNER, uuid4().hex),
    )
    model = RecordingCapture()
    app = chat_app(store, model)
    try:
        yield SimpleNamespace(app=app, model=model, store=store, db=db, root=tmp_path)
    finally:
        db.close()


async def image_turn(world):
    result = await ask(world, CHAT, text=IMAGE_QUESTION, attachments=[IMAGE])
    cid = result["conversation_id"]
    assert len(world.model.images[-1]) == 1
    return cid


@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_previous_image_is_known_on_the_next_turn_without_resending_it(world, path):
    cid = await image_turn(world)
    model_history = await world.store.get_conversation_model_context(
        OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
    assistant = [item["content"] for item in model_history["messages"] if item["role"] == "assistant"]
    assert any("<!--image_turn:" in content for content in assistant)

    detail = await world.store.get_conversation(OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
    assert "<!--image_turn:" not in str(detail)
    assert detail["messages"][-1]["content"] == ANSWER

    await ask(world, path, cid, IMAGE_FOLLOWUP)
    assert world.model.images[-1] == ()
    context = world.model.contexts[-1]
    assert "<!--image_turn" not in str(world.model.requests[-1])
    assert "사진" in context and "다시 올려" in context
    assert f"- 「{ANSWER[:60]}」" in context
    assert IMAGE["base64"] not in str(world.model.messages[-1]) + context

    await ask(world, path, cid, UNRELATED)
    assert world.model.images[-1] == ()
    assert all("<!--image_turn" not in str(request) for request in world.model.requests)
    assert IMAGE["base64"] not in str(world.model.messages[-1]) + world.model.contexts[-1]


async def test_image_turn_is_not_visible_to_another_owner_or_after_delete(world):
    cid = await image_turn(world)
    other = "usr_" + uuid4().hex
    assert await world.store.get_conversation_model_context(
        other, cid, product_scope=PRODUCT_SCOPE_CHAT) is None
    assert await world.store.trash_conversation(OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
    before = world.model.calls
    status, response = await post(world.app, CHAT, body(cid, IMAGE_FOLLOWUP))
    assert status == 404
    assert world.model.calls == before
    assert "conversation_not_found" in response


async def test_image_followup_does_not_require_an_image_capable_model(world, monkeypatch):
    cid = await image_turn(world)
    monkeypatch.setattr(chat_routes, "model_supports", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(chat_routes, "tier_image_model_ids", lambda *_args, **_kwargs: ())
    await ask(world, CHAT, cid, IMAGE_FOLLOWUP)
    assert world.model.images[-1] == ()
    assert "사진" in world.model.contexts[-1]


def test_strip_turn_markers_keeps_input_and_limits_recent_three():
    messages = []
    for number in range(4):
        messages.append({"role": "assistant", "content": f"답 {number}{IMAGE_TURN_MARKER}"})
    messages.append({"role": "assistant", "content": f"검색 답{SEARCH_EVIDENCE_MARKER}"})
    original = [dict(item) for item in messages]
    cleaned, note = strip_turn_markers(messages)
    assert messages == original
    assert cleaned is not messages
    assert all("<!--image_turn" not in str(item) for item in cleaned)
    assert all("<!--search_evidence_used" not in str(item) for item in cleaned)
    assert "내부 표시" not in note and "모델 입력" not in note
    assert note.count("[이전 사진 대화]") == 1
    assert note.count("[이전 검색]") == 1
    assert "이 앞선 답변은" not in note and "아래 앞선 답변은" in note
    assert "답 0" not in note
    for text in ("답 1", "답 2", "답 3", "검색 답"):
        assert text in note
    assert "사진" in note and "다시 올려" in note
    assert "검색하지 않았다고" in note


def test_image_note_is_written_once_with_three_prefix_lines_for_four_answers():
    messages = [
        {"role": "assistant", "content": f"사진 답 {number}{IMAGE_TURN_MARKER}"}
        for number in range(4)
    ]
    _, note = strip_turn_markers(messages)
    assert note.count("[이전 사진 대화]") == 1
    prefix_lines = [line for line in note.splitlines() if line.startswith("- 「")]
    assert len(prefix_lines) == 3
    assert "사진 답 0" not in note
    assert "내부 표시" not in note and "모델 입력" not in note
