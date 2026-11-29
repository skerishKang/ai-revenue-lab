"""Windows 콘솔의 부호 없는 종료 코드를 부호 있는 32비트로 정규화한다.

Windows의 콘솔 보고(GetExitCodeProcess)는 종료 상태를 부호 없는 32비트 DWORD로
돌려주므로 helper가 `exit -1`을 4294967295로 보고한다. 결과 요약 줄·저장 행·감사·
MCP 도구 응답이 모두 같은 부호 있는 값을 보도록, 결과 접수 경계(`_oracle_mesh_read_result_verify`)
에서 한 번 정규화한다. 정규화는 2³¹ 이상 2³² 미만 값에만 적용하고 다른 값은 그대로 둔다.
"""
from __future__ import annotations

import pytest

from app import oracle_mesh_read_return_routes as routes
from app import oracle_mesh_result_projection as projection
from test_7814_oracle_mesh_read_result_table import (
    DISPATCH, NONCE, SECRET, FakeHistory, _state,
)
from test_oracle_mesh_read_return import Request, call, result_body


class RecordingHistory(FakeHistory):
    def __init__(self, consume_override):
        super().__init__(consume=consume_override)
        self.first_result_args = None
        self.append_args = None

    async def record_oracle_mesh_first_result(self, **kwargs):
        self._record("first_result")
        self.first_result_args = kwargs
        return True

    async def append_local_task_result(self, **kwargs):
        self._record("append")
        self.append_args = kwargs
        return True


COMMAND_DISPATCH = {
    "dispatch_id": DISPATCH, "run_id": "run-oracle-1",
    "user_id": "product-user-1", "claim": "first", "kind": "command",
    "command_id": "cmd-1", "revision_ref": "rev-1",
    "command_text": "dir", "termination": "exited",
}


def _run(monkeypatch, exit_code):
    history = RecordingHistory(consume_override=COMMAND_DISPATCH)
    monkeypatch.setattr(routes, "_channel_source", lambda request: object())
    monkeypatch.setattr(projection, "_channel_source", lambda request: object())
    monkeypatch.setattr(routes, "_channel_proof", lambda request, source: True)
    monkeypatch.setattr(projection, "_channel_proof", lambda request, source: True)
    body = result_body(DISPATCH, NONCE, exit_code=exit_code)
    request = Request(body, _state(history), secret=SECRET)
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
