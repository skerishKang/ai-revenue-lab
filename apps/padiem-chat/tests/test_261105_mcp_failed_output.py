"""#6812 후속: 비0 종료한 PC 셸이 '연결 불가'로 보이지 않게 한다.

exit 1로 끝난 작업의 출력은 사용자에게 가장 중요한 정보입니다. 출력이 없거나
읽지 못한 경우에도 상태와 종료 코드는 남기고, 그 사실을 구분되는 코드로
알립니다. `unavailable`은 결과 자체를 받지 못한 경우에만 남깁니다.
"""
from __future__ import annotations

import asyncio

import pytest
from types import SimpleNamespace

from app import mcp_gateway_shell as shell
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


def _read(history, monkeypatch, original_text):
    if original_text is None:
        monkeypatch.setattr(shell, "_read_original", _none)
    else:
        async def _original(request, **kwargs):
            return original_text
        monkeypatch.setattr(shell, "_read_original", _original)
    receipts = ReceiptStore()
    receipts.job_id = JOB_ID
    receipts.identity = _identity()
    return asyncio.run(shell.execute_pc_shell_read(
        _request(history, receipts), identity=_identity(), subject_id=SUBJECT,
        arguments={"job_id": JOB_ID},
    ))


async def _none(request, **kwargs):
    return None


def test_nonzero_exit_keeps_status_exit_code_and_output(monkeypatch):
    history = CommonHistory()
    history.state, history.exit_code, history.termination = "failed", 1, "exited"
    history.output = "K_lipvoice\r\n"
    result = _read(history, monkeypatch, history.output)
    assert result["status"] == "failed"
    assert result["exit_code"] == 1
    assert result["output"] == "K_lipvoice\r\n"
    assert result["audit"] == {"exit_code": 1, "output_bytes": 12, "output_truncated": False}
    assert "unavailable" not in str(result)


def test_nonzero_exit_without_stored_output_is_not_a_connection_failure(monkeypatch):
    history = CommonHistory()
    history.state, history.exit_code, history.termination = "failed", 1, "exited"
    result = _read(history, monkeypatch, None)
    assert result["status"] == "failed"
    assert result["exit_code"] == 1
    assert result["output"] == ""
    assert result["code"] == "pc_output_unavailable"
    assert result["output_ref"] is None
    assert "PC 작업이 끝났지만" in result["answer"]


def test_zero_byte_clean_exit_is_normal_empty_output(monkeypatch):
    history = CommonHistory()
    history.state, history.exit_code, history.termination = "done", 0, "exited"
    history.output = ""
    result = _read(history, monkeypatch, None)
    assert result["status"] == "completed"
    assert result["exit_code"] == 0
    assert result["output"] == ""
    assert result["output_ref"] is None
    assert result.get("code") is None
    assert result["answer"] == "출력 없음(0바이트)"
    assert result["audit"] == {"exit_code": 0, "output_bytes": 0, "output_truncated": False}


def test_zero_byte_failed_exit_keeps_failure_without_claiming_output_loss(monkeypatch):
    history = CommonHistory()
    history.state, history.exit_code, history.termination = "failed", 1, "exited"
    history.output = ""
    result = _read(history, monkeypatch, None)
    assert result["status"] == "failed"
    assert result["exit_code"] == 1
    assert result["output"] == ""
    assert result["output_ref"] is None
    assert result.get("code") is None
    assert result["answer"] == "출력 없음(0바이트)"
    assert result["audit"] == {"exit_code": 1, "output_bytes": 0, "output_truncated": False}


def test_output_read_failure_has_its_own_code(monkeypatch):
    history = CommonHistory()
    history.state, history.exit_code, history.termination = "failed", 1, "exited"
    history.output = "boom\n"

    async def _broken(**kwargs):
        raise RuntimeError("store read failed")

    history.read_pc_output = _broken
    result = _read(history, monkeypatch, history.output)
    assert result["status"] == "failed"
    assert result["exit_code"] == 1
    assert result["code"] == "pc_output_read_failed"
    assert "unavailable" not in str(result)


def test_clean_exit_is_still_completed(monkeypatch):
    history = CommonHistory()
    history.state, history.exit_code, history.termination = "done", 0, "exited"
    result = _read(history, monkeypatch, history.output)
    assert result["status"] == "completed"
    assert result["output"] == "hello world"
    assert result.get("code") is None


def test_unknown_job_stays_denied(monkeypatch):
    history = CommonHistory()
    result = asyncio.run(shell.execute_pc_shell_read(
        SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(history_store=history))),
        identity=_identity(), subject_id=SUBJECT,
        arguments={"job_id": "dsp_" + "9" * 32},
    ))
    assert result["status"] == "denied"
    assert result["code"] == "pc_job_not_found"
    assert "output" not in result
    assert result != {}


def test_finish_timeout_preserves_output_and_next_read_returns_it(monkeypatch):
    """마무리 호출이 느려도 이미 맡긴 출력은 다음 읽기에서 사라지지 않는다."""
    history = CommonHistory()
    history.state, history.exit_code, history.termination = "done", 0, "exited"
    calls = {"total": 0}

    async def flaky_writer(**kwargs):
        calls["total"] += 1
        history.output = kwargs["content"]
        if calls["total"] < 2:
            return {"pending": True, "offset": len(kwargs["content"].encode("utf-8")),
                    "size": len(kwargs["content"].encode("utf-8"))}
        return await CommonHistory.store_pc_output(history, **kwargs)

    history.store_pc_output = flaky_writer
    monkeypatch.setattr(shell, "PC_SHELL_READ_LONG_POLL_SECONDS", 0.01)
    result = _read(history, monkeypatch, history.output)
    assert result["status"] == "finishing"
    assert result["code"] == "pc_output_staging"
    assert result["retryable"] is True
    assert result["output"] == ""
    assert result["output_ref"] is None
    assert result != {}

    result = _read(history, monkeypatch, history.output)
    assert result["status"] == "completed"
    assert result["output"] == history.output
    assert result["output_ref"] is not None


def test_output_preservation_can_be_disabled_and_is_caught(monkeypatch):
    """보존 완충을 끄는 변이는 같은 읽기가 빈 터미널로 무너지는 것을 잡는다."""
    history = CommonHistory()
    history.state, history.exit_code, history.termination = "done", 0, "exited"

    async def broken_writer(**kwargs):
        return {"pending": True, "offset": 5, "size": 5}

    history.store_pc_output = broken_writer
    monkeypatch.setattr(shell, "_output_reference", lambda *args, **kwargs: _none(None))
    result = _read(history, monkeypatch, "hello")
    with pytest.raises(AssertionError):
        assert result["status"] == "finishing" and result["output"] == "" and result["code"] == "pc_output_staging"


def test_finishing_state_is_reported_and_retried(monkeypatch):
    history = CommonHistory()
    history.state = "finishing"
    monkeypatch.setattr(shell, "PC_SHELL_READ_LONG_POLL_SECONDS", 0.01)
    result = _read(history, monkeypatch, None)
    assert result["status"] == "finishing"
    assert result["code"] == "pc_output_staging"
    assert result["retryable"] is True
    assert result["answer"]
    assert result["output"] == ""
    assert result["output_ref"] is None
    assert result != {}


def test_received_result_reads_as_finishing_until_delivery_lands(monkeypatch):
    """#9588: 결과가 접수(received)됐지만 전달이 끝나지 않은 작업은 실행 중이 아니라 마무리 중으로 답한다."""
    history = CommonHistory()
    history.state, history.exit_code, history.termination = "received", 0, "exited"
    history.output = "late output\r\n"
    monkeypatch.setattr(shell, "PC_SHELL_READ_LONG_POLL_SECONDS", 0.01)
    result = _read(history, monkeypatch, history.output)
    assert result["status"] == "finishing"
    assert result["code"] == "pc_output_staging"
    assert result["retryable"] is True
    assert result["output"] == ""
    assert result["output_ref"] is None
    assert result["exit_code"] == 0
    assert result != {}

    history.state = "done"
    result = _read(history, monkeypatch, history.output)
    assert result["status"] == "completed"
    assert result["output"] == history.output
    assert result["output_ref"] is not None
