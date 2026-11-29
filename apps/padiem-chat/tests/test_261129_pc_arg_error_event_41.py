"""#41 — dispatch 전 인자 거절은 stage·exception이 남는 인자 오류로 보인다.

예전에는 게이트웨이 catch-all이 예외를 삼켜 unavailable 하나로 끝났고, 어느
단계에서 어떤 예외였는지가 로그에 남지 않았다. 지금은 엔진이 인자를 거절하면
mcp_operation 이벤트에 stage와 예외 클래스 이름·code만 남고, 사용자에게는
"인자 오류(code)"로 보인다 — 인자 값·경로·토큰은 어디에도 남기지 않는다.
"""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

from app.claw_pc_read_command import (
    pc_read_chunk_command,
    pc_read_length,
    pc_read_offset,
)
from app.mcp_gateway_dispatch import (
    _engine_refusal_fields,
    _log_operation,
    refusal_exception,
)

ARGUMENT_CAUSE = "ToolHandlerError: pc_file_arguments_invalid: A relative path is required"


def _error(*, code="chat_pc_engine_unavailable", cause=None):
    return SimpleNamespace(code=code, cause=cause)


def test_the_refusing_class_is_read_back_without_any_text():
    assert refusal_exception(_error(cause=ARGUMENT_CAUSE)) == "ToolHandlerError"


def test_a_cause_without_a_class_records_nothing():
    assert refusal_exception(_error(cause=None)) is None
    assert refusal_exception(_error(cause="A relative path is required")) is None
    assert refusal_exception(_error(cause="E:\\work\\a.txt: nope")) is None


def test_an_argument_refusal_is_answered_as_an_argument_error():
    fields = _engine_refusal_fields(_error(cause=ARGUMENT_CAUSE), "pc_file_arguments_invalid")
    assert fields == {
        "stage": "mcp_gateway_engine_refusal",
        "exception": "ToolHandlerError",
        "answer": "인자 오류(pc_file_arguments_invalid)",
    }


def test_a_non_argument_refusal_keeps_the_owners_wording():
    fields = _engine_refusal_fields(_error(cause="ToolHandlerError: pc_files_denied: x"),
                                    "pc_files_denied")
    assert fields == {"stage": "mcp_gateway_engine_refusal", "exception": "ToolHandlerError"}


class _Sink(logging.Handler):
    """Records the logger's own messages; the journal handler writes to stderr."""

    def __init__(self):
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def _event_of(audit, outcome) -> dict:
    sink = _Sink()
    logger = logging.getLogger("padiem_chat.request")
    logger.addHandler(sink)
    try:
        _log_operation(audit, (outcome or {}).get("status", "unavailable"), outcome=outcome)
    finally:
        logger.removeHandler(sink)
    lines = [line for line in sink.lines if '"mcp_operation"' in line]
    assert lines, sink.lines
    return json.loads(lines[-1])


def test_the_event_carries_stage_exception_and_code():
    audit = {"tool_name": "pc_read", "arguments": {"path": "a.txt"},
             "identity": {"device_id": "dev_" + "d" * 24}}
    event = _event_of(audit, {
        "code": "pc_file_arguments_invalid",
        "stage": "mcp_gateway_engine_refusal",
        "exception": "ToolHandlerError",
    })
    assert event["event"] == "mcp_operation"
    assert event["stage"] == "mcp_gateway_engine_refusal"
    assert event["exception"] == "ToolHandlerError"
    assert event["code"] == "pc_file_arguments_invalid"
    assert "a.txt" not in json.dumps(event)


def test_the_event_ignores_a_stage_that_is_not_a_short_code():
    audit = {"tool_name": "pc_read", "arguments": {"path": "a.txt"}, "identity": {}}
    event = _event_of(audit, {"stage": "E:\\work\\a.txt token=secret",
                              "exception": "bad value"})
    assert "stage" not in event and "exception" not in event


def test_the_range_values_are_the_ones_the_read_assembler_takes():
    """#41 — 엔진이 넘기는 값이 실제 범위 조립(claw_pc_read_command)과 맞는다."""
    assert pc_read_offset(0) == 0
    assert pc_read_length(1000) == 1000
    command = pc_read_chunk_command(root="C:\\", relative="a.txt", offset=0, length=1000)
    assert "$offset=[int64]0" in command
    assert "$length=[int64]1000" in command
