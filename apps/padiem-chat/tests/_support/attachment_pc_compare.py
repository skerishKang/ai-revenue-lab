"""외부 PC는 PcSave로 대신하고 업로드 원본부터 대화 연결까지 실제 저장 경로를 쓴다."""
import hashlib
import json
from types import SimpleNamespace

from app import chat_routes, file_lane
from app.chat_attachment_links import attachment_object_keys, record_attachment
from app.queue_store_proxy import QueueForwardingHistoryStore, QueueStoreClient
from app.tus_chat_attachment import ChatAttachmentStore

from _support.answer_lanes import LaneModel
from _support.compare_usage import MeasuredUsage
from _support.pc_attachment_save import CONVERSATION, OWNER, PcSave
from _support.turn_save import body, chat_app, last_sse, post, saved_turns, sign_in

CHAT = "/api/chat"
STREAM = CHAT + "/stream"
QUESTION = "첨부를 바탕화면에 저장해줘"
FILE = "file_" + "c" * 32
DATA = b"hello"
MODEL = "모델이 보낸 답입니다."


class _Bucket:
    def __init__(self):
        meta = {"attachment_id": FILE, "user_id": OWNER, "name": "a.txt",
                "media_type": "text/plain", "size_bytes": len(DATA),
                "sha256": hashlib.sha256(DATA).hexdigest()}
        self.objects = dict(zip(attachment_object_keys(OWNER, FILE), [DATA, json.dumps(meta).encode()]))

    async def get(self, key):
        return SimpleNamespace(body=self.objects[key]) if key in self.objects else None


class _MeasuredPc(PcSave):
    commands = 0

    async def _dispatch(self, request, **kwargs):
        self.commands += 1
        return await super()._dispatch(request, **kwargs)


class _LocalQueue(QueueStoreClient):
    def __init__(self, store):
        self.store = store

    async def call(self, method, **kwargs):
        return await getattr(self.store, method)(**kwargs)


async def observe(monkeypatch, first, second, confirm):
    sign_in(monkeypatch)
    for module in (chat_routes, file_lane):
        monkeypatch.setattr(module, "auth_ready", lambda request: True)
        monkeypatch.setattr(module, "current_user_id", lambda request: OWNER)
    pc = _MeasuredPc(monkeypatch, confirm_writes=confirm, inline=True)
    db = pc.connection
    db.isolation_level = None  # #10521: 승인 저장이 스스로 묶음을 연다. 운영 저장소처럼 자동 묶음을 끈다.
    store = QueueForwardingHistoryStore(pc.store, _LocalQueue(pc.store))
    model = LaneModel([(MODEL, "stop")] * 2)
    gate = MeasuredUsage(db, OWNER)
    app = chat_app(store, model)
    app.state.usage_gate_enforced = True
    app.state.usage_gate = gate
    app.state.chat_attachment_store = ChatAttachmentStore(_Bucket())
    app.state.file_lane_client = None
    await record_attachment(store.db, attachment_id=FILE, user_id=OWNER, size_bytes=len(DATA))

    async def send(path, text, **kwargs):
        status, raw = await post(app, path, body(CONVERSATION, text, **kwargs))
        if raw.startswith("event:"):
            frames = [last_sse(part) for part in raw.strip().split("\n\n") if part.startswith("event:")]
            event, reply = frames[-1]
            assert event == "done" and reply["done"] is True
            answer = "".join(data["delta"] for name, data in frames if name == "delta")
            assert not any(name == "error" for name, _ in frames)
            responses = [data for _, data in frames]
        else:
            reply = json.loads(raw)
            answer = reply.get("answer")
            responses = [reply]
        assert all(not item.get(key) for item in responses for key in ("sources", "evidence", "citations"))
        assert not db.execute("SELECT 1 FROM messages WHERE sources IS NOT NULL").fetchall()
        assert [tuple(row) for row in db.execute(
            "SELECT id,user_id,size_bytes FROM chat_attachments")] == [(FILE, OWNER, len(DATA))]
        stored = await app.state.chat_attachment_store.read_owner_attachment(OWNER, FILE)
        assert stored and stored[1] == DATA
        links = [tuple(row) for row in db.execute(
            "SELECT attachment_id,user_id,conversation_id FROM chat_attachment_links")]
        assert model.calls == len(model.received)
        assert all('"네"' in request for request in model.received)
        return {
            "http": status, "error": (reply.get("error") or {}).get("code"),
            "error_code": reply.get("error_code"), "turn": reply.get("turn_status"),
            "answer": answer, "conversation": reply.get("conversation_id"),
            "history": saved_turns(db), "links": links, "waiting": len(pc.waiting_cards()),
            "commands": pc.commands, "writes": pc.saved_paths(),
            "model": model.calls, "usage": gate.calls,
        }

    try:
        results = [await send(first, QUESTION, attachments=[{"type": "file", "file_id": FILE}])]
        if second:
            results.append(await send(second, "네"))
        return results
    finally:
        db.close()
