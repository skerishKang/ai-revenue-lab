"""#21: 저장·읽기 실패를 소리 없이 삼키지 않고 한 줄 로그를 남긴다.

승인 기록 저장(mcp_gateway_dispatch)과 원문 출력 읽기·출력 사본 저장
(mcp_gateway_shell._read_original·_output_reference)의 except는 응답 코드만
남기고 원인을 알 수 없었다. 동작과 응답은 그대로 두고, 예외 클래스 이름과
걸린 시간(ms)만 한 줄 남긴다. 예외 메시지 원문·파일 내용·토큰은 로그에 없다.

``padiem_chat.request`` 로거는 journal_host가 stderr 핸들러를 붙이고 전파를
끄므로 caplog 대신 로거에 직접 캡처 핸들러를 붙여 검사한다. 시험 구조 규칙
(#8054 래칫)에 따라 다른 시험 파일을 import하지 않고, 셸 스냅숏 경계가 부르는
최소 스토어 더블을 이 파일 안에 직접 둔다(공용 fixture ``_support``만 재사용).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from types import SimpleNamespace

import pytest

from app import mcp_gateway_shell as shell
from _support.mcp_gateway_transport import MODERN, gateway, post  # noqa: F401 (fixture)


CONVERSATION_ID = "chat_" + "b" * 32
OPERATION_LOGGER = "padiem_chat.request"
UID = "usr_" + "a" * 32
DEVICE = "dev_" + "c" * 32
TOKEN = "mcp_" + "f" * 32
JOB_ID = "dsp_" + "b" * 32
RUN_ID = "run_fixture"
SUBJECT = "sub_" + "7" * 32


class ReceiptStore:
    def __init__(self):
        self.job_id = None
        self.identity = None

    async def owns_job_receipt(self, *, identity, job_id):
        return job_id == self.job_id and identity == self.identity


class CommonHistory:
    """셸 스냅숏 경계가 부르는 메서드만 응답하는 최소 스토어 더블."""

    def __init__(self):
        self.state = "pending"
        self.claimed = True
        self.termination = None
        self.exit_code = None
        self.output = "hello world"
        self.output_ref = None

    def _row(self):
        raw = self.output.encode("utf-8")
        return {
            "dispatch_id": JOB_ID, "user_id": UID, "device_id": DEVICE,
            "run_id": RUN_ID, "kind": "command", "state": self.state,
            "claimed": self.claimed, "termination": self.termination,
            "exit_code": self.exit_code, "command_id": "oracle_mesh_cmd_" + "1" * 32,
            "revision_ref": "rev_1", "result_sha256": hashlib.sha256(raw).hexdigest(),
            "result_bytes": len(raw),
        }

    async def get_oracle_mesh_dispatch_for_owner(self, *, user_id, dispatch_id):
        if user_id == UID and dispatch_id == JOB_ID:
            return self._row()
        return None

    async def get_pc_output_dispatch_for_owner(self, *, user_id, dispatch_id):
        return await self.get_oracle_mesh_dispatch_for_owner(
            user_id=user_id, dispatch_id=dispatch_id)

    async def get_claw_run(self, user_id, run_id):
        if user_id == UID and run_id == RUN_ID:
            return {"run_id": RUN_ID, "conversation_id": "conv_fixture"}
        return None

    async def store_pc_output(self, **kwargs):
        self.output_ref = {"handle": "a" * 64,
                           "size": len(kwargs["content"].encode("utf-8")),
                           "truncated": False}
        self.output = kwargs["content"]
        return self.output_ref

    async def read_pc_output(self, **kwargs):
        raw = self.output.encode("utf-8")
        data = raw[kwargs["offset"]:kwargs["offset"] + kwargs["length"]]
        return {"handle": kwargs["handle"], "content": data.decode("utf-8")}


def _request(history=None, receipts=None):
    state = SimpleNamespace(
        history_store=history or CommonHistory(),
        mcp_gateway_store=receipts or ReceiptStore(),
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


def _identity():
    return {"user_id": UID, "device_id": DEVICE, "token_id": TOKEN}


def _receipts():
    receipts = ReceiptStore()
    receipts.job_id = JOB_ID
    receipts.identity = _identity()
    return receipts


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.WARNING)
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())


@pytest.fixture
def operation_log():
    capture = _Capture()
    logger = logging.getLogger(OPERATION_LOGGER)
    logger.addHandler(capture)
    try:
        yield capture
    finally:
        logger.removeHandler(capture)


def _operation_records(capture):
    return [json.loads(message) for message in capture.messages
            if '"event":"mcp_operation"' in message]


class OriginalFailureHistory(CommonHistory):
    async def read_oracle_mesh_original(self, **kwargs):
        raise RuntimeError("original store down")


def test_read_original_failure_leaves_one_log_line(operation_log):
    history = OriginalFailureHistory()
    request = _request(history, ReceiptStore())
    result = asyncio.run(shell._read_original(
        request, uid=UID, dispatch=history._row(),
        run_row={"conversation_id": CONVERSATION_ID},
    ))
    assert result is None
    records = _operation_records(operation_log)
    assert len(records) == 1
    assert records[0]["event"] == "mcp_operation"
    assert records[0]["status"] == "pc_output_unavailable"
    assert records[0]["stage"] == "mcp_gateway_shell"
    assert records[0]["exception"] == "RuntimeError"
    assert type(records[0]["elapsed_ms"]) is int and records[0]["elapsed_ms"] >= 0
    assert "store down" not in json.dumps(records)


def test_output_store_failure_leaves_one_log_line_and_keeps_the_answer(monkeypatch, operation_log):
    history = CommonHistory()
    history.state, history.exit_code, history.termination = "failed", 1, "exited"

    async def broken_store(**kwargs):
        raise RuntimeError("output store down")

    history.store_pc_output = broken_store

    async def ok_original(request, **kwargs):
        return "before"

    monkeypatch.setattr(shell, "_read_original", ok_original)
    result = asyncio.run(shell.execute_pc_shell_read(
        _request(history, _receipts()), identity=_identity(), subject_id=SUBJECT,
        arguments={"job_id": JOB_ID},
    ))
    # The answer keeps the 261105 shape: status and exit code stay, the store
    # problem is its own code — the log line is the only new thing.
    assert result["status"] == "failed" and result["exit_code"] == 1
    assert result["code"] == "pc_output_unavailable" and result["output_ref"] is None
    assert "PC 작업이 끝났지만" in result["answer"]
    records = _operation_records(operation_log)
    assert len(records) == 1
    assert records[0]["status"] == "pc_output_unavailable"
    assert records[0]["exception"] == "RuntimeError"
    assert "output store down" not in json.dumps(records)


def test_approval_store_failure_leaves_one_log_line_and_keeps_the_answer(gateway, operation_log):
    async def broken_create_approval(**kwargs):
        raise RuntimeError("approval store down")

    gateway.store.create_approval = broken_create_approval
    response = post(gateway, "tools/call", version=MODERN, params={
        "name": "pc_write", "arguments": {"path": "docs/a.txt", "content": "hello"},
    })
    pending = response.json()["result"]["structuredContent"]
    assert pending["status"] == "unavailable" and pending["code"] == "mcp_approval_store_failed"
    assert response.json()["result"]["isError"] is True
    records = _operation_records(operation_log)
    assert len(records) == 1
    assert records[0]["status"] == "mcp_approval_store_failed"
    assert records[0]["stage"] == "mcp_gateway_dispatch"
    assert records[0]["exception"] == "RuntimeError"
    assert type(records[0]["elapsed_ms"]) is int and records[0]["elapsed_ms"] >= 0
    assert "approval store down" not in json.dumps(records)
