"""One attachment question, verified through both public Chat request paths."""
from __future__ import annotations

import json

import pytest

from _support.pc_transport import _selected_stream_bridge
from app.canonical_orchestration_bridge import CanonicalSubjectB62EngineOrchestrationBridge
from _support.pc_attachment_save import CONVERSATION, OWNER, ROOTS, PcSave
from _support.queue_backed_command_store import wrapped_store
from _support.turn_save import ScriptedModel, body, chat_app, last_sse, post, sign_in
from app import chat_attachment_links as links
from app import chat_routes, file_lane
from app.config import Settings
from app.history import D1HistoryStore
from app.local_r2 import ThreadedLocalDiskR2
from app.queue_store_proxy import QueueForwardingHistoryStore
from app.tus_chat_attachment import ChatAttachmentStore
from app.usage_gate import D1UsageCounterStore, UsageGate

CHAT = "/api/chat"
STREAM = "/api/chat/stream"
SAVE = "첨부를 바탕화면에 저장해줘"
DESKTOP_ROOT = next(root["path"] for root in ROOTS if root["label"] == "바탕화면")
OTHER_ROOT = next(root["path"] for root in ROOTS if root["label"] == "문서") + "/other"


class Screen:
    def __init__(self, monkeypatch, tmp_path, confirm=True):
        sign_in(monkeypatch)
        self.pc = PcSave(monkeypatch, confirm_writes=confirm, inline=True)
        self.db = self.pc.connection
        self.db.isolation_level = None
        self.store, inner = wrapped_store(self.db)
        assert isinstance(self.store, QueueForwardingHistoryStore)
        assert isinstance(inner, D1HistoryStore)
        self.pc.store = self.pc.request.app.state.history_store = self.store
        self.model = ScriptedModel(*[("일반 답", "done")] * 4)
        self.app = chat_app(self.store, self.model)
        bridge, self.transport, self.resolver = _selected_stream_bridge(monkeypatch, with_resolver=True)
        assert isinstance(bridge, CanonicalSubjectB62EngineOrchestrationBridge) and bridge.ready
        self.app.state.orchestration_bridge = bridge
        self.app.state.oracle_mesh_return_source = self.pc.request.app.state.oracle_mesh_return_source
        self.app.state.usage_gate_enforced = True
        self.app.state.usage_gate = UsageGate(
            Settings(runtime_mode="b14", quota_salt="synthetic"), D1UsageCounterStore(inner.db),
        )
        self.files = ChatAttachmentStore(ThreadedLocalDiskR2(tmp_path / "objects"))
        self.app.state.chat_attachment_store = self.files
        self.path = tmp_path / "source"
        monkeypatch.setattr(chat_routes, "current_user_id", lambda request: OWNER)
        monkeypatch.setattr(file_lane, "auth_ready", lambda request: True)
        monkeypatch.setattr(file_lane, "current_user_id", lambda request: OWNER)

    async def upload(self, name="a.txt"):
        self.path.write_bytes(name.encode())
        meta = await self.files.save(user_id=OWNER, name=name, media_type="text/plain", source_path=self.path)
        file_id = meta["attachment_id"]
        await links.record_attachment(self.store.db, attachment_id=file_id, user_id=OWNER,
                                      size_bytes=meta["size_bytes"])
        return {"type": "file", "file_id": file_id}

    async def say(self, path, text="네", cid=CONVERSATION, **extra):
        status, raw = await post(self.app, path, body(cid, text=text, **extra))
        if path == STREAM and status == 200:
            event, reply = last_sse(raw)
            assert event == "done"
            return status, reply
        return status, json.loads(raw)

    def usage(self):
        return dict(self.db.execute(
            "SELECT bucket_type, SUM(request_count) FROM live_usage_buckets GROUP BY bucket_type"))

    async def ask(self, *items):
        status, result = await self.say(CHAT, SAVE, attachments=list(items) or [await self.upload()])
        assert status == 200
        assert result["turn_status"] == "needs_confirmation"
        assert result["conversation_id"] == CONVERSATION
        assert not self.pc.sent and not self.model.calls and not self.usage()
        return result


@pytest.fixture
def screen(monkeypatch, tmp_path):
    case = Screen(monkeypatch, tmp_path)
    try:
        yield case
    finally:
        case.db.close()
