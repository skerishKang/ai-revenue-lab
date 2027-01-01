"""Chat stream: direct dispatch, verified tool offers and PC progress."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from _support import pc_http_boundary as h
from app import chat_routes as routes, chat_pc_drive
from app.model_first import pc_tools_for_context
from app.b14_client import ChatStreamEvent, ChatToolCall


DEVICE_ID = "wYx8HR9Ou4C96Ys63dY8lYktUiTPf7PwRM8lclcOvW3V4KTM1Auk@Dd2cdXxSOwp"
PC_TEXT = "내 PC의 D드라이브 파일 목록을 봐줘"


class _Stream:
    def __init__(self, events):
        self._events = list(events)
        self.closed = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._events:
            raise StopAsyncIteration
        return self._events.pop(0)

    async def aclose(self):
        self.closed = True


class _B14:
    def __init__(self, events):
        self.events = events
        self.calls = []

    def stream_text_auto(
        self, messages, *, skill=None, additional_system_context=None,
        tools=(), tool_choice=None,
    ):
        self.calls.append(
            {
                "messages": messages,
                "skill": skill,
                "additional_system_context": additional_system_context,
                "tools": tuple(tools),
                "tool_choice": tool_choice,
            }
        )
        return _Stream(self.events)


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


def _evidence():
    return [
        SimpleNamespace(
            id="web-1",
            title="예시",
            url="https://example.test/a",
            snippet="근거",
            retrieved_at="2026-11-03T00:00:00Z",
            provider="test",
            source_type="web",
        )
    ]


class _Grounding:
    def decide(self, messages, *, skill, explicit_search=False, util_scope=None):
        from _support.grounding_decision import decide
        return decide(messages, explicit_search=explicit_search, util_scope=util_scope)

    def can_search(self, messages):
        return True

    async def prepare(
        self, messages, *, skill=None, additional_system_context=None,
        explicit_search=False, util_scope=None,
    ):
        return SimpleNamespace(
            prepared=SimpleNamespace(context="웹 검색 근거", evidence=_evidence()),
            error=None,
        )


def _direct_events():
    return [
        ChatStreamEvent(delta_content="안녕"),
        ChatStreamEvent(delta_content="하세요"),
        ChatStreamEvent(done=True),
    ]

def _app(monkeypatch, b14, *, gate=None, online=False, tools=True):
    app, bridge, store = h._wire(monkeypatch, selected=online, mesh_ready=online, tools_declared=tools)
    app.state.b14_client = b14
    app.state.usage_gate_enforced = gate is not None
    app.state.usage_gate = gate
    return app, bridge, store


def _send(app, text, **fields):
    async def run():
        async with h._client(app) as client:
            return await client.post("/api/chat/stream", headers={"Origin": h.ORIGIN},
                                     json={"messages": [{"role": "user", "content": text}], **fields})
    return asyncio.run(run())


def _frames(response):
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    return [{"type": kind, **data} for kind, data in h.sse_frames(response.text)]


def test_direct_answer_streams_and_saves_once(monkeypatch):
    b14 = _B14(_direct_events())
    gate = _Gate()
    app, bridge, store = _app(monkeypatch, b14, gate=gate)
    appended = []
    original = store.append_exchange

    async def record(uid, cid, text, answer, **options):
        appended.append((text, answer))
        return await original(uid, cid, text, answer, **options)

    monkeypatch.setattr(store, "append_exchange", record)
    frames = _frames(_send(app, "안녕", tier="free"))
    assert bridge.requests == []
    assert len(b14.calls) == len(gate.calls) == 1
    assert b14.calls[0]["tools"] == ()
    assert appended == [("안녕", "안녕하세요")]
    assert frames[-1]["done"] is True
    assert "error" not in frames[-1] and "partial" not in frames[-1]
    assert frames[-1]["conversation_id"] == "chat_" + "n" * 32
    assert [frame["type"] for frame in frames] == ["meta", "progress", "delta", "delta", "done"]
    assert frames[1] == {
        "type": "progress", "kind": "answer_started", "sequence": 1,
        "label": "답변을 만드는 중이에요",
    }
    assert "".join(frame["delta"] for frame in frames if frame["type"] == "delta") == "안녕하세요"


def test_general_turn_inside_an_open_lane_does_not_force_tools(monkeypatch):
    b14 = _B14(_direct_events())
    app, bridge, _ = _app(monkeypatch, b14, online=True)
    frames = _frames(_send(app, "파일 형식이 뭐야?", tier="plus"))
    assert frames[-1]["type"] == "done" and bridge.requests == []
    assert b14.calls[0]["tool_choice"] == "auto"
    assert b14.calls[0]["tools"] == chat_pc_drive.pc_tools_for_turn("파일 형식이 뭐야?")


def test_web_grounding_keeps_evidence_on_the_direct_answer(monkeypatch):
    b14 = _B14(_direct_events())
    app, _, _ = _app(monkeypatch, b14)
    app.state.auto_grounding = _Grounding()
    frames = _frames(_send(app, "오늘 뉴스 알려줘", tier="free"))
    assert "".join(f["delta"] for f in frames if f["type"] == "delta") == "안녕하세요"
    body = frames[-1]
    assert body["answer_status"] == "answered_with_evidence"
    assert body["evidence"][0]["id"] == "web-1"
    assert body["tool"]["id"] == "web_search"
    assert "웹 검색 근거" in (b14.calls[0]["additional_system_context"] or "")

def test_usage_denial_stops_before_any_model_or_engine_call(monkeypatch):
    b14 = _B14(_direct_events())
    gate = _Gate(allowed=False)
    app, bridge, _ = _app(monkeypatch, b14, gate=gate)
    response = _send(app, "안녕", tier="free")
    assert response.status_code == 429
    assert b14.calls == bridge.requests == []
    assert len(gate.calls) == 1


def test_offline_selected_pc_withholds_tools_and_explains_the_pc(monkeypatch):
    import app.pc_work_context as pc_context_module

    b14 = _B14(_direct_events())
    app, bridge, _ = _app(monkeypatch, b14)

    async def offline(request, *, owner_id):
        return "선택한 PC가 꺼져 있거나 연결이 끊겨 있습니다. PC 작업을 실행하지 마세요."

    monkeypatch.setattr(pc_context_module, "build_pc_work_context_text", offline)
    frames = _frames(_send(app, PC_TEXT, tier="free"))
    assert bridge.requests == [] and b14.calls[0]["tools"] == ()
    assert "꺼져" in b14.calls[0]["additional_system_context"]
    assert "".join(f["delta"] for f in frames if f["type"] == "delta") == "안녕하세요"


def test_route_without_native_tool_support_withholds_pc_tools(monkeypatch):
    b14 = _B14(_direct_events())
    app, bridge, _ = _app(monkeypatch, b14, online=True, tools=False)
    frames = _frames(_send(app, PC_TEXT, tier="free"))
    assert frames[-1]["type"] == "done"
    assert len(b14.calls) == 1 and b14.calls[0]["tools"] == ()
    assert bridge.requests == []


def test_pc_tools_are_intersected_with_the_server_scope():
    context = {"pc_tools": {"device_id": DEVICE_ID, "allowed_scopes": ["query_drives"]}}
    assert [tool.name for tool in pc_tools_for_context(context, PC_TEXT)] == ["query_drives"]
    context["pc_tools"]["allowed_scopes"] = ["files_list", "files"]
    assert {tool.name for tool in pc_tools_for_context(context, PC_TEXT)} == {"files_list", "files"}


def test_write_tool_is_offered_unless_the_turn_refuses_a_change():
    context = {
        "pc_tools": {
            "device_id": DEVICE_ID,
            "allowed_scopes": ["files", "files_write"],
        }
    }
    ordinary_read = {tool.name for tool in pc_tools_for_context(context, "파일 목록 보여줘")}
    writing = {tool.name for tool in pc_tools_for_context(context, "이 파일 고쳐줘")}
    refused = {tool.name for tool in pc_tools_for_context(context, "파일을 바꾸지 말고 목록만 보여줘")}
    assert ordinary_read == {"files", "files_write"}
    assert writing == {"files", "files_write"}
    assert refused == {"files"}


def test_direct_path_uses_the_same_dispatch_guard(monkeypatch):
    b14 = _B14(_direct_events())
    app, _, _ = _app(monkeypatch, b14)
    seen = {}

    async def _guard(request, model_id, store, catalog):
        seen["guard"] = (model_id, store, catalog)
        return "guard"

    def _apply(client, guard):
        seen["apply"] = (client, guard)
        return client

    monkeypatch.setattr(routes, "create_guard_from_request", _guard)
    monkeypatch.setattr(routes, "apply_guard_to_client", _apply)
    app.state.central_model_policy_store = "policy-store"
    app.state.b14_catalog_source = "catalog"
    assert _frames(_send(app, "안녕", tier="free"))[-1]["type"] == "done"
    assert isinstance(seen["guard"][0], str) and seen["guard"][0]
    assert seen["guard"][1:] == ("policy-store", "catalog")
    assert seen["apply"] == (b14, "guard")
    assert len(b14.calls) == 1


def test_unoffered_tool_call_is_refused_before_the_lane(monkeypatch):
    b14 = _B14(
        [ChatStreamEvent(tool_call=ChatToolCall(id="tc1", name="files_edit", arguments={}))]
    )
    sent = []
    app, bridge, _ = _app(monkeypatch, b14, online=True)

    async def lane(request, **kwargs):
        sent.append(kwargs)
        raise AssertionError("must not invoke an unoffered tool")

    monkeypatch.setattr(chat_pc_drive, "execute_chat_pc_drive_lane", lane)
    frames = _frames(_send(app, "내 PC의 파일 목록만 보여줘", tier="free"))
    assert "files_edit" not in {tool.name for tool in b14.calls[0]["tools"]}
    assert frames[-1]["type"] == "error"
    assert frames[-1]["error"]["code"] == "chat_pc_tool_unsupported"
    assert sent == bridge.requests == []


def _tool_turn(monkeypatch, b14):
    app, bridge, _ = _app(monkeypatch, b14, online=True)
    sent = []

    async def lane(request, **kwargs):
        sent.append(kwargs)
        return "PC 작업 결과", "chat_pc_saved"

    monkeypatch.setattr(chat_pc_drive, "execute_chat_pc_drive_lane", lane)
    response = _send(app, PC_TEXT, tier="plus", device_id=h.DEVICE)
    frames = _frames(response)
    assert len(b14.calls) == 1
    assert b14.calls[0]["tools"] == chat_pc_drive.pc_tools_for_turn(PC_TEXT)
    assert b14.calls[0]["tool_choice"] == "required"
    assert len(sent) == 1 and sent[0]["selected_tool"] == "files"
    assert frames[-1]["conversation_id"] == "chat_pc_saved"
    assert bridge.requests == []
    assert h.DEVICE not in response.text
    assert "tenant-1" not in response.text
    return response, frames


def test_model_first_tool_sends_p01_progress_frames(monkeypatch):
    b14 = _B14(
        [ChatStreamEvent(tool_call=ChatToolCall(id="model-private-id", name="files", arguments={}))]
    )
    response, frames = _tool_turn(monkeypatch, b14)
    assert response.status_code == 200
    # #stage-card: fixed stage copy and one sequence across tool + answer.
    assert [frame["type"] for frame in frames] == ["meta", "progress", "progress", "progress", "delta", "done"]
    # PR1.1 (나): tool selection reads as preparation; the executing wording
    # only follows a real dispatch (pc_progress), which this lane has no
    # mid-flight signal for, so completion replaces the preparing row.
    assert frames[1] == {
        "type": "progress", "kind": "tool_started", "sequence": 1, "label": "PC 작업을 준비하는 중이에요",
    }
    assert frames[2] == {
        "type": "progress", "kind": "tool_completed", "sequence": 2, "label": "PC 작업을 마쳤어요",
    }
    assert frames[3] == {
        "type": "progress", "kind": "answer_started", "sequence": 3,
        "label": "답변을 만드는 중이에요",
    }
    assert all(set(frame) <= {"type", "kind", "sequence", "label", "stage", "elapsed_ms", "delta", "done", "stream",
                               "conversation_id", "message_id", "usage", "answer_status", "evidence", "tool",
                               "turn_status"}
               for frame in frames)
    assert frames[-1]["turn_status"] == "complete"
    assert "model-private-id" not in response.text


@pytest.mark.parametrize("event_shape", ["separate", "combined_first", "combined_later"])
def test_model_first_keeps_thought_before_a_tool_call(monkeypatch, event_shape):
    tool_call = ChatStreamEvent(
        tool_call=ChatToolCall(id="private-tool-call", name="files", arguments={})
    )
    if event_shape == "separate":
        events = [
            ChatStreamEvent(delta_thought="도구를 준비합니다."),
            tool_call,
        ]
        expected_thought = ["도구를 준비합니다."]
    elif event_shape == "combined_first":
        events = [ChatStreamEvent(delta_thought="도구를 준비합니다.", tool_call=tool_call.tool_call)]
        expected_thought = ["도구를 준비합니다."]
    else:
        events = [
            ChatStreamEvent(delta_thought="도구를 "),
            ChatStreamEvent(delta_thought="준비합니다.", tool_call=tool_call.tool_call),
        ]
        expected_thought = ["도구를 ", "준비합니다."]
    response, frames = _tool_turn(monkeypatch, _B14(events))
    frame_types = [frame["type"] for frame in frames]
    assert frame_types == ["meta", *("thought" for _ in expected_thought),
                           "progress", "progress", "progress", "delta", "done"]
    assert [frame["text"] for frame in frames if frame["type"] == "thought"] == expected_thought
    assert frames[-2] == {"type": "delta", "delta": "PC 작업 결과"}
    assert "private-tool-call" not in response.text
