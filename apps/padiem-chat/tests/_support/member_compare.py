"""회원 채팅 비교용: 요청마다 별도 DB와 PC 큐 대역을 쓴다."""
import json
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from app.app_factory import create_app
from app.byok_client import CustomProviderClient
from app.byok_credentials import D1CustomProviderCredentialStore
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.model_policy import current_request_tier_id, current_verified_member_grade
from app.queue_store_proxy import QueueForwardingHistoryStore, QueueStoreClient

from _support import byok_product_e2e as keys
from _support.answer_lanes import ANSWER, LaneModel
from _support.compare_usage import MeasuredUsage
from _support.turn_save import OWNER, open_store, post, saved_turns

CUSTOM = {"custom": {"provider": keys.PROVIDER_ID, "model": keys.MODEL_ID}}
PROJECT = "proj_" + "a" * 32


class MemberModel(LaneModel):
    def __init__(self):
        super().__init__([])
        self.requests = []

    def _next(self, messages, options):
        skill = options.pop("skill")
        self.requests.append({
            "tier": current_request_tier_id(), "verified": current_verified_member_grade(),
            "messages": [dict(message) for message in messages], "skill": skill.id, **options,
        })
        return ANSWER, "stop"


def decode(text):
    if not text.startswith("event:"):
        return json.loads(text)
    frames = keys.sse_events(text)
    name, last = frames[-1]
    assert name in ("done", "error")
    return {**last, "answer": "".join(data["delta"] for kind, data in frames if kind == "delta")}


async def observe(path: str, payload: dict) -> dict:
    raw, db = open_store()
    with closing(db):
        queue = Mock(spec=QueueStoreClient)
        queue.call.side_effect = AssertionError("PC 큐 호출")
        store = QueueForwardingHistoryStore(raw, queue)
        db.execute("INSERT INTO projects (id,user_id,name,instructions,created_at,updated_at) "
                   "VALUES (?, ?, '별빛', '보라색으로 표시', '2026-01-01', '2026-01-01')",
                   (PROJECT, OWNER))
        credentials = D1CustomProviderCredentialStore(
            SqliteD1(db), key_secret=keys.CUSTOM_KEY_SECRET, session_secret=keys.SESSION_SECRET,
            cipher=keys.FakeAuthenticatedCipher())
        if "custom" in payload:
            await credentials.save(user_id=OWNER, provider_id=keys.PROVIDER_ID, api_key=keys.CUSTOM_KEY)
        provider = keys.ProviderRecorder()
        app = create_app(Settings(runtime_mode="mock", byok_via_b14=False),
                         custom_credential_store=credentials,
                         custom_provider_client=CustomProviderClient(transport=provider.transport))
        app.state.history_store = store
        model = MemberModel()
        app.state.b14_client = model
        access = AsyncMock(return_value={"status": "approved", "tier": "plus"})
        app.state.b66_member_admin_store = SimpleNamespace(runtime_access=access, is_admin=False)
        gate = MeasuredUsage(db)
        app.state.usage_gate_enforced, app.state.usage_gate = True, gate
        status, text = await post(app, path, payload)
        assert text.startswith("event:") == (path.endswith("/stream") and status == 200)
        reply = decode(text)
        assert all(call.args == (OWNER,) for call in access.await_args_list)
        for i in range(len(provider.requests)):
            assert str(provider.requests[i].url) == keys.PROVIDER_URL
            assert provider.authorization(i) == "Bearer " + keys.CUSTOM_KEY
        return dict(project_id=reply.get("project_id"),
                    status=status, error=reply.get("error", {}).get("code"), answer=reply.get("answer"),
                    model=model.requests, custom=[provider.sent(i) for i in range(len(provider.requests))],
                    saved=saved_turns(db), projects=[tuple(row) for row in db.execute(
                        "SELECT user_id,project_id,id=? FROM conversations", (reply.get("conversation_id"),))],
                    attachments=list(db.execute("SELECT attachment_id FROM chat_attachment_links")),
                    sources=[row[0] for row in db.execute("SELECT sources FROM messages ORDER BY rowid")],
                    usage=gate.calls, pc=queue.call.call_count, access=access.call_count)
