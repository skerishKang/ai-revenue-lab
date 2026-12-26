"""#5347: 실제 Chat 스트림이 B14에 보내는 등급별 제품 이름과 작업 지침."""
import asyncio
from types import SimpleNamespace

import pytest

from app import chat_routes, b14_client
from app.config import Settings
from _support.pc_http_boundary import chat_request, stream_body, sse_frames
from padiem_ai_core.dispatch_preinstruction import render_product_identity_instruction

OWNER = "usr_" + "b" * 32
IDENTITY_TEXT = "너 누구야?"

class _History:
    def __init__(self) -> None:
        self.saved: list[dict] = []

    async def get_conversation(self, user_id, conversation_id, *, product_scope):
        return {}

    async def append_exchange(self, user_id, conversation_id, user_text, answer, *, product_scope):
        self.saved.append({"user_text": user_text, "answer": answer})
        return "chat_" + "s" * 32


class _GradeStore:
    def __init__(self, tier: str) -> None:
        self.tier = tier

    async def is_google_admin(self, user_id):
        return False

    async def runtime_access(self, user_id):
        return {"status": "approved", "tier": self.tier}


class RecordingClient(b14_client.B14Client):
    def __init__(self):
        super().__init__(Settings(runtime_mode="b14"))
        self.requests = []

    async def _stream_core(self, request, **kwargs):
        self.requests.append(request)
        yield b14_client.ChatStreamEvent(delta_content="ok")
        yield b14_client.ChatStreamEvent(done=True)


def _instruction(monkeypatch, tier):
    monkeypatch.setattr(chat_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(chat_routes, "current_user_id", lambda request: OWNER)
    client = RecordingClient()
    payload = {"messages": [{"role": "user", "content": IDENTITY_TEXT}]}
    if tier:
        payload["tier"] = tier
    request = chat_request(payload, _History(), client)
    request.app.state.b66_member_admin_store = _GradeStore(tier or "free")
    status, raw = asyncio.run(stream_body(request))
    assert status == 200 and sse_frames(raw)[-1][0] == "done", raw
    assert len(client.requests) == 1
    return client.requests[0].agent.system_instruction


@pytest.mark.parametrize("tier", ["max", "free", None])
def test_verified_identity_reaches_the_chat_request(monkeypatch, tier):
    # Chat stream binds the Free tier when the browser did not specify one.
    assert _instruction(monkeypatch, tier) == render_product_identity_instruction("chat", tier or "free")


def test_skill_instruction_is_preserved_after_the_product_identity(monkeypatch):
    original = b14_client._execution_request

    def with_skill(*args, **fields):
        fields["skill"] = SimpleNamespace(
            id="writing", title="글쓰기", short_description="writing",
            system_instruction="약속된 문체 규칙을 유지한다.", task_type="general",
            optimize_for="balanced", max_tokens=None,
        )
        return original(*args, **fields)

    monkeypatch.setattr(b14_client, "_execution_request", with_skill)
    system_instruction = _instruction(monkeypatch, "max")
    expected_identity = render_product_identity_instruction("chat", "max")
    assert system_instruction.startswith(expected_identity)
    assert "약속된 문체 규칙을 유지한다." in system_instruction
