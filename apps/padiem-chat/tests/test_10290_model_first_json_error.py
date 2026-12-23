"""#10290 a JSON turn whose model call raises answers with the closed error body.

Synthetic identifiers only; no provider call, PC, or queue service is reached.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from app import chat_pc_drive as lane
from app import orchestration_routes as routes
from app.b14_client import ChatRuntimeError, ChatStreamEvent, ChatToolCall
from app.chat_pc_drive import ChatPCDriveError

OWNER = "usr_" + "a" * 32
DEVICE = "dev_" + "a" * 32


class _Stream:
    def __init__(self, events, error):
        self.events, self.error = list(events), error

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.events:
            return self.events.pop(0)
        if self.error is not None:
            raise self.error
        raise StopAsyncIteration

    async def aclose(self):
        return None


def _post_json_turn(monkeypatch, *, events, error=None, lane_error=None,
                    body=None, sent=None):
    import app.pc_work_context as pc_context_module

    async def _context(request, *, uid, requested_device_id=None, user_text=None):
        return {
            "pc_tools": {"device_id": DEVICE, "allowed_scopes": ["files_write"]},
            "subject_id": "sub_" + "a" * 32, "workspace_id": "ws_" + "a" * 32,
        }

    async def _supported(request, model_id):
        return True

    async def _no_pc_text(request, *, owner_id):
        return None

    async def _lane(request, **kwargs):
        raise lane_error

    monkeypatch.setattr(routes, "_bridge", lambda request: SimpleNamespace(ready=True))
    monkeypatch.setattr(routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(routes, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(lane, "resolve_chat_pc_stream_context", _context)
    monkeypatch.setattr(lane, "chat_pc_route_declares_tools", _supported)
    monkeypatch.setattr(lane, "execute_chat_pc_drive_lane", _lane)
    monkeypatch.setattr(pc_context_module, "build_pc_work_context_text", _no_pc_text)
    request = Request({
        "type": "http", "method": "POST", "path": "/api/orchestration",
        "headers": [(b"content-type", b"application/json"), (b"accept", b"application/json")],
    })
    request.scope["app"] = SimpleNamespace(state=SimpleNamespace(
        orchestration_bridge=SimpleNamespace(ready=True),
        orchestration_stream_enabled=True, model_first_enabled=True,
        history_store=SimpleNamespace(), usage_gate_enforced=False, usage_gate=None,
        b14_client=SimpleNamespace(
            stream_text_auto=lambda messages, **kwargs: (
                sent is not None and sent.append(kwargs), _Stream(events, error))[1]),
        auto_grounding=None, settings=SimpleNamespace(runtime_mode="mock"),
    ))
    request._body = json.dumps(body or {
        "messages": [{"role": "user", "content": "PC에 메모.txt 저장해줘"}],
        "tier": "plus", "device_id": DEVICE,
    }).encode("utf-8")
    response = asyncio.run(routes.api_orchestration(request))
    return response.status_code, json.loads(response.body)


@pytest.mark.parametrize("error,status,code,message", [
    (ChatRuntimeError(503, "b14_stream_failed", "모델 응답을 받지 못했습니다."),
     503, "b14_stream_failed", "모델 응답을 받지 못했습니다."),
    (RuntimeError("raw provider text"),
     502, "model_first_failed", "답변을 불러오지 못했습니다. 다시 시도해 주세요."),
])
def test_json_turn_model_stream_error_returns_the_defined_error(
        monkeypatch, error, status, code, message):
    got_status, payload = _post_json_turn(monkeypatch, events=[], error=error)

    assert got_status == status
    assert payload["error"]["code"] == code
    assert payload["error"]["message"] == message
    assert "raw provider text" not in json.dumps(payload, ensure_ascii=False)


@pytest.mark.parametrize("error,status,code,message", [
    (ChatPCDriveError("pc_step_failed", "PC 작업을 이어 가지 못했습니다.", 503),
     503, "pc_step_failed", "PC 작업을 이어 가지 못했습니다."),
    (RuntimeError("raw provider text"),
     502, "model_first_failed", "답변을 불러오지 못했습니다. 다시 시도해 주세요."),
])
def test_json_turn_tool_model_error_returns_the_defined_error(
        monkeypatch, error, status, code, message):
    call = ChatStreamEvent(tool_call=ChatToolCall(id="tc1", name="files_write", arguments={}))
    got_status, payload = _post_json_turn(monkeypatch, events=[call], lane_error=error)

    assert got_status == status
    assert payload["error"]["code"] == code
    assert payload["error"]["message"] == message
    assert "raw provider text" not in json.dumps(payload, ensure_ascii=False)


@pytest.mark.parametrize("history,text,choice", [
    ([("user", "PC에 notes.txt 저장해줘"), ("assistant", "`notes.txt` 파일을 저장할까요?")],
     "네", "required"),
    ([("user", "안녕"), ("assistant", "안녕하세요. 무엇을 도와드릴까요?")], "네", "auto"),
    ([], "파일 형식 차이를 설명해 줘", "auto"),
    ([], "PC에 메모.txt 저장해줘", "required"),
])
def test_only_a_yes_to_a_pc_question_or_a_clear_pc_turn_requires_a_tool(
        monkeypatch, history, text, choice):
    sent: list[dict] = []
    messages = [{"role": role, "content": content} for role, content in [*history, ("user", text)]]
    _post_json_turn(monkeypatch, events=[], error=RuntimeError("stop here"), sent=sent,
                    body={"messages": messages, "tier": "plus"})
    assert [call.get("tool_choice", "auto") for call in sent] == [choice]
