"""#9588 후속: 실행 중 읽기가 경과 시간과 재시도 안내를 함께 돌려준다.

긴 명령이 도는 동안 읽기는 상태만으로는 호출 쪽이 멈춤으로 보기 쉽다.
실행 중 응답에 경과 시간·쌓인 바이트·재시도 가능 표시·다음 확인 권장
간격을 싣고, 완료 뒤 읽기는 기존대로 출력과 종료 코드를 돌려준다.
"""
from __future__ import annotations

import asyncio

from app import mcp_gateway_shell as shell
from app.mcp_gateway_transport import _static_tool_definitions
from _support.mcp_pc_shell import (
    DEVICE,
    JOB_ID,
    SUBJECT,
    TOKEN,
    UID,
    CommonHistory,
    ReceiptStore,
    _request,
)


def _identity():
    return {"user_id": UID, "device_id": DEVICE, "token_id": TOKEN}


def _receipts():
    receipts = ReceiptStore()
    receipts.job_id = JOB_ID
    receipts.identity = _identity()
    return receipts


def _read(history, arguments):
    return asyncio.run(shell.execute_pc_shell_read(
        _request(history, _receipts()), identity=_identity(), subject_id=SUBJECT,
        arguments=arguments,
    ))


def test_running_read_carries_elapsed_retryable_and_retry_interval(monkeypatch):
    history = CommonHistory()
    history.state = "pending"
    monkeypatch.setattr(shell, "_dispatch_age_seconds", lambda dispatch, **_: 42)
    monkeypatch.setattr(shell, "PC_SHELL_READ_LONG_POLL_SECONDS", 0.01)
    monkeypatch.setattr(shell, "PC_SHELL_READ_PROBE_SECONDS", 0.001)
    result = _read(history, {"job_id": JOB_ID})
    assert result["status"] == "running"
    assert result["elapsed_seconds"] == 42
    assert result["retryable"] is True
    assert result["next_check_after_seconds"] == shell.PC_SHELL_READ_RETRY_SECONDS
    assert result["committed_bytes"] == 0
    assert result["output"] == ""


class _StoredHistory(CommonHistory):
    async def get_pc_output_dispatch_for_owner(self, *, user_id, dispatch_id):
        row = await super().get_pc_output_dispatch_for_owner(
            user_id=user_id, dispatch_id=dispatch_id)
        if row is None:
            return None
        return {**row, "job_operation": {"op": "shell", "detached": True},
                "_mcp_start_tool": "pc_shell_start"}


def test_accumulated_bytes_grow_across_running_reads(monkeypatch):
    history = _StoredHistory()
    history.state = "pending"
    pages = {
        0: {"output": "abc", "offset": 0, "bytes_returned": 3,
            "next_offset": 3, "committed_bytes": 3, "eof": False},
        3: {"output": "defg", "offset": 3, "bytes_returned": 4,
            "next_offset": 7, "committed_bytes": 7, "eof": False},
    }

    async def fake_page(_history, *, user_id, job_id, offset, length):
        return dict(pages[offset])

    monkeypatch.setattr(shell, "read_reported_shell_page", fake_page)
    monkeypatch.setattr(shell, "_dispatch_age_seconds", lambda dispatch, **_: 9)
    first = _read(history, {"job_id": JOB_ID, "offset": 0, "wait_seconds": 5})
    assert first["status"] == "running"
    assert first["output"] == "abc"
    assert first["committed_bytes"] == 3
    assert first["next_offset"] == 3
    assert first["elapsed_seconds"] == 9
    assert first["retryable"] is True

    second = _read(history, {"job_id": JOB_ID, "offset": first["next_offset"],
                             "wait_seconds": 5})
    assert second["status"] == "running"
    assert second["output"] == "defg"
    assert second["committed_bytes"] == 7
    assert second["next_offset"] == 7
    assert second["next_check_after_seconds"] == shell.PC_SHELL_READ_RETRY_SECONDS


def test_completed_read_still_returns_output_and_exit_code(monkeypatch):
    history = CommonHistory()
    history.state, history.exit_code, history.termination = "done", 0, "exited"
    text = "finished output\r\n"

    async def _original(request, **kwargs):
        return text

    monkeypatch.setattr(shell, "_read_original", _original)
    result = _read(history, {"job_id": JOB_ID})
    assert result["status"] == "completed"
    assert result["output"] == text
    assert result["exit_code"] == 0
    assert "next_check_after_seconds" not in result
    assert "elapsed_seconds" not in result


def test_shell_tool_descriptions_tell_callers_to_reread():
    tools = {tool["name"]: tool for tool in _static_tool_definitions(
        shell_user_mode_enabled=True)}
    assert "안내된 간격으로 다시 읽어" in tools["pc_shell_read"]["description"]
    assert "몇 분 걸릴 수 있습니다" in tools["pc_shell_read"]["description"]
    assert "안내된 간격으로 다시 읽어" in tools["pc_shell_start"]["description"]
    assert "몇 분 걸릴 수 있으며" in tools["pc_shell_start"]["description"]
