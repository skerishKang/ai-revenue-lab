"""#7814 채팅에 남은 입력 거절과 정상 답을 이전 골든 표와 대조한다."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import chat_routes
from app.b14_client import ChatStreamEvent
from _support.pc_http_boundary import chat_request, stream_body, sse_frames, RecordingModel

GOLDEN_PATH = (
    Path(__file__).resolve().parent
    / "fixtures" / "answer_orchestration_7814_intake.json"
)

class _Store:
    def __init__(self, conversation=None):
        self.appended = []
        self.conversation = conversation

    async def get_conversation(self, uid, conversation_id, **kwargs):
        return self.conversation

    async def append_exchange(self, user_id, conversation_id, user_text, answer, **kwargs):
        self.appended.append((user_text, answer))
        return "chat_saved"


class _Gate:
    def __init__(self, allowed=True):
        self.allowed = allowed
        self.calls = []

    async def authorize(self, *, raw_ip, user_id):
        self.calls.append((raw_ip, user_id))
        return SimpleNamespace(
            allowed=self.allowed,
            code="usage_denied",
            user_message="사용 한도를 초과했습니다.",
            status_code=429,
            retry_after_seconds=1,
        )


@pytest.mark.parametrize("case, extra", [
    ("not_applicable", {"attachments": [{"name": "a.txt"}]}),
    ("conversation_not_found", {"conversation_id": "missing"}),
    ("usage_denied", {}),
])
def test_intake_refusal_matches_the_pre_refactor_golden(case, extra, monkeypatch):
    golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))[case]
    monkeypatch.setattr(chat_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(chat_routes, "current_user_id", lambda request: "owner")
    model, store = RecordingModel(), _Store()
    request = chat_request({"messages": [{"role": "user", "content": "안녕"}], "tier": "free", **extra}, store, model)
    request.app.state.usage_gate_enforced = True
    gate = request.app.state.usage_gate = _Gate(allowed=False)
    status, raw = asyncio.run(stream_body(request))
    assert status == golden["status"]
    assert raw == golden["body"].encode()
    assert model.calls == golden["calls"]["b14"] == []
    assert gate.calls == ([(None, "owner")] if case == "usage_denied" else [])
    assert not store.appended


def test_chat_answer_matches_the_pre_refactor_golden(monkeypatch):
    golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))["model_first_direct"]
    expected = json.loads(golden["body"])
    monkeypatch.setattr(chat_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(chat_routes, "current_user_id", lambda request: "owner")

    class Model:
        def __init__(self):
            self.calls = []

        async def stream_text_auto(self, messages, **options):
            self.calls.append({"skill": str(options.get("skill")),
                               "tools": [tool.name for tool in options.get("tools", ())],
                               "tool_choice": str(options.get("tool_choice"))})
            yield ChatStreamEvent(delta_content="안녕")
            yield ChatStreamEvent(delta_content="하세요")
            yield ChatStreamEvent(done=True)

    store, model = _Store(), Model()
    request = chat_request({"messages": [{"role": "user", "content": "안녕"}], "tier": "free"}, store, model)
    request.app.state.usage_gate_enforced = True
    gate = request.app.state.usage_gate = _Gate()
    status, raw = asyncio.run(stream_body(request))
    assert status == golden["status"] == 200
    frames = sse_frames(raw)
    assert [name for name, _ in frames] == ["meta", "progress", "delta", "delta", "done"]
    assert "".join(data["delta"] for name, data in frames if name == "delta") == expected["answer"]
    assert frames[-1][1]["conversation_id"] == expected["conversation_id"]
    assert store.appended == [("안녕", expected["answer"])]
    assert model.calls == golden["calls"]["b14"]
    assert gate.calls == [(None, "owner")]
