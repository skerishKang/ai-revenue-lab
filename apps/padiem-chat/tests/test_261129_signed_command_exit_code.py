"""Windows 콘솔의 부호 없는 종료 코드를 부호 있는 32비트로 정규화한다.

Windows의 콘솔 보고(GetExitCodeProcess)는 종료 상태를 부호 없는 32비트 DWORD로
돌려주므로 helper가 `exit -1`을 4294967295로 보고한다. 결과 요약 줄·저장 행·감사·
MCP 도구 응답이 모두 같은 부호 있는 값을 보도록, 결과 접수 경계(`_oracle_mesh_read_result_verify`)
에서 한 번 정규화한다. 정규화는 2³¹ 이상 2³² 미만 값에만 적용하고 다른 값은 그대로 둔다.

시험 구조 규칙(#8054 래칫)에 따라 다른 시험 파일을 import하지 않고, 이 파일 안에
접수 경계가 부르는 최소 스토어 더블과 요청 더블을 직접 둔다.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
from types import SimpleNamespace

import pytest

from app import oracle_mesh_read_return_routes as routes
from app import oracle_mesh_result_projection as projection


DISPATCH = "dsp-" + "a" * 28
NONCE = "nonce-fixture-0123456789"
SECRET = secrets.token_urlsafe(32)
OUTPUT_TEXT = "PADIEM MESHCENTRAL SINGLE-PC TXT TEST\nEND_OF_FILE\n"
CONVERSATION_ID = "chat_" + "a" * 32

COMMAND_DISPATCH = {
    "dispatch_id": DISPATCH, "run_id": "run-oracle-1",
    "user_id": "product-user-1", "claim": "first", "kind": "command",
    "command_id": "cmd-1", "revision_ref": "rev-1",
    "command_text": "dir", "termination": "exited",
}


def result_body(exit_code):
    raw = OUTPUT_TEXT.encode("utf-8")
    return {
        "dispatch_id": DISPATCH, "nonce": NONCE,
        "termination": "exited", "exit_code": exit_code,
        "content_utf8": OUTPUT_TEXT,
        "content_sha256": hashlib.sha256(raw).hexdigest(),
        "content_bytes": len(raw),
    }


class Request:
    def __init__(self, data, state):
        self.app = SimpleNamespace(state=state)
        raw = json.dumps(data).encode("utf-8")
        self.headers = {"content-type": "application/json",
                        "content-length": str(len(raw))}
        self._data = raw

    async def body(self):
        return self._data


def call(handler, request):
    response = asyncio.run(handler(request))
    return response.status_code, json.loads(response.body), response.headers


class FakeHistory:
    """접수 경계가 부르는 메서드만 응답하는 최소 스토어 더블."""

    def __init__(self, consume_override):
        self.consume_override = consume_override
        self.calls = []
        self.first_result_args = None
        self.append_args = None

    def _record(self, name):
        self.calls.append(name)

    async def consume_oracle_mesh_dispatch(self, **kwargs):
        self._record("consume")
        if isinstance(self.consume_override, Exception):
            raise self.consume_override
        return self.consume_override

    async def finish_oracle_mesh_dispatch(self, **kwargs):
        self._record("finish")
        return True

    async def mark_oracle_mesh_store_failed(self, **kwargs):
        self._record("failed")
        return True

    async def record_oracle_mesh_first_result(self, **kwargs):
        self._record("first_result")
        self.first_result_args = kwargs
        return True

    async def store_oracle_mesh_original(self, **kwargs):
        self._record("original")
        return b"ok"

    async def get_claw_run(self, *args, **kwargs):
        self._record("get_run")
        return {"run_id": "run-oracle-1", "conversation_id": CONVERSATION_ID,
                "workspace_id": "ws-1", "status": "waiting"}

    async def append_local_task_result(self, **kwargs):
        self._record("append")
        self.append_args = kwargs
        return True

    async def seal_run_terminal(self, **kwargs):
        self._record("seal")
        return True


def _state(history):
    return SimpleNamespace(
        history_store=history,
        oracle_mesh_return_source=SimpleNamespace(),
        control_plane_identity_authority=SimpleNamespace(),
        mesh_device_presence_store=None,
    )


def _run(monkeypatch, exit_code):
    history = FakeHistory(consume_override=COMMAND_DISPATCH)
    monkeypatch.setattr(routes, "_channel_source", lambda request: object())
    monkeypatch.setattr(projection, "_channel_source", lambda request: object())
    monkeypatch.setattr(routes, "_channel_proof", lambda request, source: True)
    monkeypatch.setattr(projection, "_channel_proof", lambda request, source: True)
    request = Request(result_body(exit_code), _state(history))
    status, payload, _ = call(routes.oracle_mesh_read_result, request)
    return status, payload, history


def test_unsigned_dword_exit_code_is_stored_and_shown_signed(monkeypatch):
    status, payload, history = _run(monkeypatch, 4294967295)
    assert status == 200
    assert history.first_result_args["exit_code"] == -1
    assert history.append_args["summary"] == "exited/-1"
    assert "종료 코드: -1" in history.append_args["content"]


@pytest.mark.parametrize(("wire_code", "stored"), [
    (4294967295, -1),
    (4294967294, -2),
    (2147483647, 2147483647),
    (-1, -1),
    (0, 0),
])
def test_exit_code_normalization_bounds(monkeypatch, wire_code, stored):
    _, _, history = _run(monkeypatch, wire_code)
    assert history.first_result_args["exit_code"] == stored
