"""두 채팅 주소에 같은 입력을 날것으로 보내고, 받은 거절과 남은 흔적을 같은 칸으로 읽는다."""
from __future__ import annotations

import asyncio
from dataclasses import replace
import json
from unittest.mock import AsyncMock

from _support import byok_product_e2e as keys
from _support.answer_lanes import ANSWER, LaneModel, prepare
from _support.attachment_compare import FILE, PNG, upload
from _support.compare_usage import MeasuredUsage
from _support.pc_transport import _selected_stream_bridge
from _support.turn_save import OWNER, body, chat_app, open_store, saved_turns
from app import chat_routes, file_lane
from app.canonical_orchestration_bridge import CanonicalSubjectB62EngineOrchestrationBridge
from app.queue_store_proxy import QueueForwardingHistoryStore

PATHS = ("/api/chat", "/api/chat/stream")
OCTET = "application/octet-stream"
LIMIT = 700
DOC = {"type": "document", "name": "a.txt", "media_type": "text/plain", "text": "sky-713"}
PHOTO = {"type": "image", "name": "dot.png", "media_type": "image/png", "base64": PNG}
IMAGE = {"type": "image", "name": "dot.png", "media_type": "image/png"}
CUSTOM = {"custom": {"provider": keys.PROVIDER_ID, "model": keys.MODEL_ID}}


def say(text="안녕하세요", **more):
    return json.dumps(body(text=text, **more), ensure_ascii=False).encode()


def frame(header, original=b"x"):
    head = json.dumps(header).encode()
    return len(head).to_bytes(4, "big") + head + original


def sized(raw, size):
    return raw + b" " * (size - len(raw))


# 이름: (본문, 요청에 더할 것, 앱을 바꾸는 말)
INPUTS = {
    "plain": (say(), {}, ()),
    "at-the-limit": (sized(say(), LIMIT), {}, ("small",)),
    "declared-too-large": (sized(say(), LIMIT + 1), {}, ("small",)),
    "really-too-large": (sized(say(), LIMIT + 1), {"length": b"10"}, ("small",)),
    "bad-length": (say(), {"length": b"ten"}, ("small",)),
    "not-utf8": (b"\xff\xfe", {}, ()),
    "not-json": (b"{", {}, ()),
    "not-an-object": (b"[]", {}, ()),
    "unknown-field": (say(extra=1), {}, ()),
    "old-screen": (say(mode="auto"), {}, ()),
    "no-messages": (json.dumps({"messages": []}).encode(), {}, ()),
    "attachments-not-a-list": (say(attachments="a.txt"), {}, ()),
    "unknown-attachment": (say(attachments=[{"type": "video"}]), {}, ()),
    "text-and-bytes": (say(attachments=[{**DOC, "base64": "eA=="}]), {}, ()),
    "wrong-bytes": (say(attachments=[{**PHOTO, "base64": "eHh4"}]), {}, ()),
    "own-file": (say(attachments=[{"type": "file", "file_id": FILE}]), {}, ("file",)),
    "somebody-elses-file": (say(attachments=[{"type": "file", "file_id": FILE}]), {}, ("file", "stranger")),
    "file-without-login": (say(attachments=[{"type": "file", "file_id": FILE}]), {}, ("file", "guest")),
    "frame-too-short": (b"\x00\x00", {"type": OCTET}, ()),
    "frame-header-too-big": (b"\xff\xff\xff\xff" + b"x" * 9, {"type": OCTET}, ()),
    "frame-with-two": (frame(body(attachments=[IMAGE, IMAGE])), {"type": OCTET}, ()),
    "frame-with-other-type": (frame(body(attachments=[{**IMAGE, "type": "file"}])), {"type": OCTET}, ()),
    "frame-that-is-no-photo": (frame(body(attachments=[IMAGE])), {"type": OCTET + "; charset=x"}, ()),
    "photo-and-tool": (say(attachments=[PHOTO], tool="web_search", tool_input="a"), {}, ()),
    "deep-research": (say(tool="deep_research", tool_input="a"), {}, ()),
    "document-without-login": (say(attachments=[DOC]), {}, ("guest", "live")),
    "photo-no-model-reads": (say(attachments=[PHOTO]), {}, ("live", "blind")),
    "photo-no-model-reads-without-login": (say(attachments=[PHOTO]), {}, ("live", "blind", "guest")),
    "own-model-with-document": (say(attachments=[DOC], **CUSTOM), {}, ()),
    "own-model-without-login": (say(**CUSTOM), {}, ("guest",)),
    "project-without-login": (say(project_id="proj_" + "b" * 32), {}, ("guest",)),
    "bad-conversation": (say(conversation_id="../x"), {}, ()),
    "unknown-tier": (say(tier="gold"), {}, ()),
    "higher-tier-with-document": (say(tier="pro", attachments=[DOC]), {}, ()),
    "administrator-tier": (say(tier="admin", attachments=[DOC]), {}, ()),
    "session-start": (say("PC 세션 시작 `dir`"), {}, ("session",)),
    "session-broken": (say("PC 세션 아무거나"), {}, ("session",)),
    "a-key-in-the-text": (say("키 등록해줘 sk-ant-api03-" + "Ab1" * 30, attachments=[DOC]), {}, ()),
    "a-key-in-plain-text": (say("키 등록해줘 sk-ant-api03-" + "Ab1" * 30), {}, ()),
}


async def send(app, path, raw, *, type="application/json", length=None):
    sent, given = [], False

    async def receive():
        nonlocal given
        if given:
            await asyncio.Event().wait()  # 보낼 것을 다 보낸 화면은 끊지 않고 답을 기다린다
        given = True
        return {"type": "http.request", "body": raw, "more_body": False}

    async def collect(message):
        sent.append(message)

    await app({"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1", "method": "POST",
               "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "",
               "client": ("127.0.0.1", 50000), "server": ("test", 80),
               "headers": [(b"host", b"test"), (b"content-type", type.encode()),
                           (b"content-length", length or str(len(raw)).encode())]}, receive, collect)
    return sent[0]["status"], b"".join(item.get("body", b"") for item in sent).decode()


async def observe(monkeypatch, name, path):
    raw, extra, changes = INPUTS[name]
    with monkeypatch.context() as patch:
        prepare(patch)
        inner, db = open_store()
        queue, model = AsyncMock(), LaneModel([(ANSWER, "stop")])
        app = chat_app(QueueForwardingHistoryStore(inner, queue), model)
        bridge = _selected_stream_bridge(patch, with_resolver=True)[0]
        assert isinstance(bridge, CanonicalSubjectB62EngineOrchestrationBridge)
        app.state.orchestration_bridge = bridge
        app.state.usage_gate_enforced = True
        app.state.usage_gate = gate = MeasuredUsage(db)
        who = None if "guest" in changes else "usr_" + "9" * 32 if "stranger" in changes else OWNER
        patch.setattr(file_lane, "owner", AsyncMock(return_value=who))
        patch.setattr(chat_routes, "current_user_id", lambda _request: who)
        refusals: list[str] = []
        journal = chat_routes._journal_browser_refusal
        patch.setattr(chat_routes, "_journal_browser_refusal", lambda why: (refusals.append(why), journal(why)))
        if "small" in changes:
            patch.setattr(chat_routes, "MAX_BROWSER_BODY_BYTES", LIMIT)
        if "file" in changes:
            await upload(app, inner, DOC["text"].encode())
        if "live" in changes:
            app.state.settings = replace(app.state.settings, runtime_mode="b14")
        if "session" in changes:
            app.state.settings = replace(app.state.settings, chat_pc_session_enabled=True)
        if "blind" in changes:
            patch.setattr(chat_routes, "model_supports", lambda *_args: False)
            patch.setattr(chat_routes, "tier_image_model_ids", lambda _tier: ())
        try:
            status, text = await send(app, path, raw, **extra)
            error = json.loads(text).get("error") if text.startswith("{") else None
            return {"status": status, "error": (error["code"], error["message"]) if error else None,
                    "written_down": refusals, "model": model.calls, "usage": gate.calls,
                    "saved": sum(map(len, saved_turns(db))), "pc": len(queue.mock_calls)}
        finally:
            db.close()


__all__ = ["INPUTS", "PATHS", "observe"]
