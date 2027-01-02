"""#10681 — a save turn that already allows reading may read a file in ranges.

"견적서 다섯 개를 읽어서 엑셀로 저장해 줘" refused claw.pc.read_file_chunk while
claw.pc.read_file was open for the same owner grant. The range read rides the same
read authority as read_file, so it opens under the same condition and under no
other.
"""
from __future__ import annotations

import asyncio

from padiem_ai_core.agent_runtime import AgentStepContext

from kagent.pc_query_adapter import (
    CHAT_APP_ID,
    PC_CHAT_WRITE_TOOL_IDS,
    PC_DELETE_FILE_TOOL_ID,
    PC_READ_CHUNK_TOOL_ID,
    PC_READ_FILE_TOOL_ID,
    PC_REQUEST_SCOPE_TOOLS,
    PC_WRITE_FILE_TOOL_ID,
    StructuredPCQueryStepDriver,
)


class _Authorization:
    def __init__(self, *, allow_reads=True, allow_writes=True):
        self.app_id = CHAT_APP_ID
        write = tuple(sorted(PC_REQUEST_SCOPE_TOOLS["files_write"])) if allow_writes else ()
        reads = tuple(sorted(PC_REQUEST_SCOPE_TOOLS["files"]))
        self.granted_auth_scopes = write + (reads if allow_reads else ())
        self.externally_authorized_tools = frozenset(self.granted_auth_scopes)


def _context(text: str) -> AgentStepContext:
    return AgentStepContext.with_results(
        run_id="run_chunk_write", step_index=1, input_text=text, results=(),
    )


def _driver(decisions, *, allow_reads=True, allow_writes=True):
    steps = iter(decisions)

    async def select_step(**kwargs):
        return next(steps)

    driver = StructuredPCQueryStepDriver(select_step=select_step)
    driver.configure_request_scope(
        _Authorization(allow_reads=allow_reads, allow_writes=allow_writes),
        declared_plan="files_write", ceiling_tool_ids=PC_CHAT_WRITE_TOOL_IDS,
    )
    return driver


def test_chat_write_turn_may_read_a_file_in_ranges():
    driver = _driver(
        [{"action": "tool", "tool_id": PC_READ_CHUNK_TOOL_ID,
          "arguments": {"path": "C:/work/견적서.txt", "offset": 0, "length": 4000}},
         {"action": "tool", "tool_id": PC_WRITE_FILE_TOOL_ID,
          "arguments": {"path": "C:/work/합계.xlsx", "content": "표"}}],
    )
    first = asyncio.run(driver.next_step(_context("견적서를 읽어서 엑셀로 저장해 줘"), object()))
    assert first.invocation.tool_id == PC_READ_CHUNK_TOOL_ID
    assert driver.pc_outcome is None


def test_write_turn_without_the_read_grant_still_refuses_ranges():
    driver = _driver(
        [{"action": "tool", "tool_id": PC_READ_CHUNK_TOOL_ID,
          "arguments": {"path": "C:/work/견적서.txt", "offset": 0, "length": 4000}},
         {"action": "complete", "answer": "읽을 수 없습니다."}],
        allow_reads=False,
    )
    decision = asyncio.run(driver.next_step(_context("견적서를 읽어서 저장해 줘"), object()))
    assert decision.answer == "이 PC 작업을 할 권한이 없어요."
    assert driver.pc_outcome == "forbidden"


def test_opening_ranges_does_not_open_deleting_or_writing_alone():
    steps = iter([
        {"action": "tool", "tool_id": PC_READ_CHUNK_TOOL_ID,
         "arguments": {"path": "C:/work/견적서.txt", "offset": 0, "length": 4000}},
        {"action": "tool", "tool_id": PC_DELETE_FILE_TOOL_ID,
         "arguments": {"path": "C:/work/견적서.txt"}},
        {"action": "complete", "answer": "끝"},
    ])

    async def select_step(**kwargs):
        return next(steps)

    driver = StructuredPCQueryStepDriver(select_step=select_step)
    driver.configure_request_scope(
        _Authorization(allow_writes=False), declared_plan="files",
        ceiling_tool_ids=PC_REQUEST_SCOPE_TOOLS["files"],
    )
    first = asyncio.run(driver.next_step(_context("견적서를 나눠 읽어 줘"), object()))
    assert first.invocation.tool_id == PC_READ_CHUNK_TOOL_ID
    second = asyncio.run(driver.next_step(
        AgentStepContext.with_results(run_id="run_chunk_write", step_index=2,
                                      input_text="견적서를 나눠 읽어 줘", results=()),
        object(),
    ))
    assert second.answer == "이 PC 작업을 할 권한이 없어요."
    assert driver.pc_outcome == "forbidden"
    assert PC_WRITE_FILE_TOOL_ID not in driver._allowed_tool_ids


def test_other_products_keep_ranges_out_of_a_write_turn():
    async def select_step(**kwargs):
        return {"action": "tool", "tool_id": PC_READ_CHUNK_TOOL_ID,
                "arguments": {"path": "C:/work/견적서.txt", "offset": 0, "length": 4000}}

    driver = StructuredPCQueryStepDriver(select_step=select_step)
    auth = _Authorization()
    auth.app_id = "b54-padiem-claw"
    driver.configure_request_scope(
        auth, declared_plan="files_write",
        ceiling_tool_ids=PC_REQUEST_SCOPE_TOOLS["files_write"],
    )
    decision = asyncio.run(driver.next_step(_context("read in ranges"), object()))
    assert driver.pc_outcome == "forbidden"
    assert decision.answer == "이 PC 작업을 할 권한이 없어요."
