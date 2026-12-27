"""A Chat write turn may find and read the file it changes; other lanes do not."""
from __future__ import annotations

import asyncio

from padiem_ai_core.agent_runtime import AgentStepContext

from kagent.pc_query_adapter import (
    CHAT_APP_ID,
    PC_CHAT_WRITE_TOOL_IDS,
    PC_LIST_FILES_TOOL_ID,
    PC_MOVE_FILE_TOOL_ID,
    PC_READ_FILE_TOOL_ID,
    PC_REQUEST_SCOPE_TOOLS,
    PC_SEARCH_FILES_TOOL_ID,
    PC_WRITE_FILE_TOOL_ID,
    PC_WRITE_SCOPE_MISMATCH_ANSWER,
    StructuredPCQueryStepDriver,
)


class _Authorization:
    def __init__(self, app_id=CHAT_APP_ID, *, allow_reads=True, allow_writes=True):
        self.app_id = app_id
        write = tuple(sorted(PC_REQUEST_SCOPE_TOOLS["files_write"])) if allow_writes else ()
        reads = tuple(sorted(PC_REQUEST_SCOPE_TOOLS["files"]
                            | PC_REQUEST_SCOPE_TOOLS["files_list"]))
        self.granted_auth_scopes = write + (reads if allow_reads else ())
        self.externally_authorized_tools = frozenset(self.granted_auth_scopes)


def _context(text: str) -> AgentStepContext:
    return AgentStepContext.with_results(
        run_id="run_write_scope", step_index=1, input_text=text, results=(),
    )


def _driver(decisions, *, app_id=CHAT_APP_ID, declared_plan, ceiling,
            allow_reads=True, allow_writes=True):
    steps = iter(decisions)

    async def select_step(**kwargs):
        return next(steps)

    driver = StructuredPCQueryStepDriver(select_step=select_step)
    driver.configure_request_scope(
        _Authorization(app_id, allow_reads=allow_reads, allow_writes=allow_writes),
        declared_plan=declared_plan, ceiling_tool_ids=ceiling,
    )
    return driver


def test_chat_write_turn_finds_reads_and_moves_without_refusal():
    """The two follow-up shapes: list/read first, then the write step."""
    for first_tool, arguments in (
        (PC_LIST_FILES_TOOL_ID, {"path": "C:/work/1월자료"}),
        (PC_READ_FILE_TOOL_ID, {"path": "C:/work/작은메모.txt"}),
    ):
        driver = _driver(
            [{"action": "tool", "tool_id": first_tool, "arguments": arguments},
             {"action": "tool", "tool_id": PC_MOVE_FILE_TOOL_ID,
              "arguments": {"path": "C:/work/견적서.txt",
                            "destination": "C:/work/1월자료/견적서.txt"}}],
            declared_plan="files_write",
            ceiling=PC_CHAT_WRITE_TOOL_IDS,
        )
        first = asyncio.run(driver.next_step(_context("견적서를 그 폴더로 옮겨 줘"), object()))
        assert first.invocation.tool_id == first_tool
        assert driver.pc_outcome is None
        assert driver.scope_state["claim"]["admitted"] == "files_write"
        assert {"list", "read", "search_name", "write", "move", "delete", "mkdir"} <= set(
            driver.scope_state["claim"]["ops"]
        )
        second = asyncio.run(driver.next_step(
            AgentStepContext.with_results(run_id="run_write_scope", step_index=2,
                                          input_text="견적서를 그 폴더로 옮겨 줘", results=()),
            object(),
        ))
        assert second.invocation.tool_id == PC_MOVE_FILE_TOOL_ID
        assert driver.pc_outcome is None


def test_chat_write_turn_saves_after_reading_the_prior_note():
    driver = _driver(
        [{"action": "tool", "tool_id": PC_READ_FILE_TOOL_ID,
          "arguments": {"path": "C:/work/작은메모.txt"}},
         {"action": "tool", "tool_id": PC_WRITE_FILE_TOOL_ID,
          "arguments": {"path": "C:/work/안내문.txt", "content": "안내문"}}],
        declared_plan="files_write",
        ceiling=PC_CHAT_WRITE_TOOL_IDS,
    )
    first = asyncio.run(driver.next_step(
        _context("그 안내문을 같은 폴더에 안내문.txt로 저장해 줘"), object()))
    assert first.invocation.tool_id == PC_READ_FILE_TOOL_ID
    assert driver.scope_state["claim"]["admitted"] == "files_write"
    assert driver.pc_outcome is None


def test_other_product_write_scope_keeps_reads_blocked():
    driver = _driver(
        [{"action": "tool", "tool_id": PC_READ_FILE_TOOL_ID,
          "arguments": {"path": "C:/work/작은메모.txt"}},
         {"action": "complete", "answer": "어떤 파일을 저장할까요?"}],
        app_id="b54-padiem-claw", declared_plan="files_write",
        ceiling=PC_REQUEST_SCOPE_TOOLS["files_write"],
    )
    decision = asyncio.run(driver.next_step(_context("save note"), object()))
    assert driver.scope_state["claim"]["admitted"] == "files_write"
    assert "read" not in driver.scope_state["claim"]["ops"]
    assert decision.answer == "이 PC 작업을 할 권한이 없어요."
    assert driver.pc_outcome == "forbidden"


def test_pc_without_read_grant_keeps_reads_blocked_on_a_write_turn():
    driver = _driver(
        [{"action": "tool", "tool_id": PC_LIST_FILES_TOOL_ID, "arguments": {"path": "."}},
         {"action": "complete", "answer": "목록을 볼 수 없습니다."}],
        declared_plan="files_write", ceiling=PC_CHAT_WRITE_TOOL_IDS, allow_reads=False,
    )
    decision = asyncio.run(driver.next_step(_context("견적서를 그 폴더로 옮겨 줘"), object()))
    assert driver.scope_state["claim"]["admitted"] == "files_write"
    assert set(driver.scope_state["claim"]["ops"]) <= {"write", "move", "delete", "mkdir"}
    assert decision.answer == "이 PC 작업을 할 권한이 없어요."
    assert driver.pc_outcome == "forbidden"


def test_read_turn_never_allows_writes_or_widening_after_the_first_step():
    for tool_id, arguments in (
        (PC_WRITE_FILE_TOOL_ID, {"path": "C:/work/안내문.txt", "content": "안내문"}),
        ("claw.pc.delete_file", {"path": "C:/work/안내문.txt"}),
    ):
        driver = _driver(
            [{"action": "tool", "tool_id": PC_READ_FILE_TOOL_ID,
              "arguments": {"path": "C:/work/작은메모.txt"}},
             {"action": "tool", "tool_id": tool_id, "arguments": arguments},
             {"action": "complete", "answer": "쓰기 권한이 없습니다."}],
            declared_plan=None, ceiling=PC_REQUEST_SCOPE_TOOLS["files"],
        )
        first = asyncio.run(driver.next_step(_context("작은메모.txt 읽어 줘"), object()))
        assert first.invocation.tool_id == PC_READ_FILE_TOOL_ID
        assert driver.scope_state["claim"]["admitted"] == "files"
        second = asyncio.run(driver.next_step(
            AgentStepContext.with_results(run_id="run_write_scope", step_index=2,
                                          input_text="작은메모.txt 읽어 줘", results=()),
            object(),
        ))
        assert second.answer == "이 PC 작업을 할 권한이 없어요."
        assert driver.pc_outcome == "forbidden"
        assert driver.scope_state["claim"]["admitted"] == "files"


def test_name_search_is_admitted_on_a_chat_write_turn():
    driver = _driver(
        [{"action": "tool", "tool_id": PC_SEARCH_FILES_TOOL_ID,
          "arguments": {"query": "견적서"}}],
        declared_plan="files_write", ceiling=PC_CHAT_WRITE_TOOL_IDS,
    )
    decision = asyncio.run(driver.next_step(_context("견적서를 그 폴더로 옮겨 줘"), object()))
    assert decision.invocation.tool_id == PC_SEARCH_FILES_TOOL_ID
    assert "search_name" in driver.scope_state["claim"]["ops"]


def test_read_plan_with_engine_write_declaration_says_nothing_changed():
    for decision in (
        {"action": "tool", "tool_id": PC_MOVE_FILE_TOOL_ID,
         "arguments": {"path": "C:/work/견적서.txt",
                       "destination": "C:/work/1월자료/견적서.txt"}},
        {"plan": "files_write", "action": "tool", "tool_id": PC_MOVE_FILE_TOOL_ID,
         "arguments": {"path": "C:/work/견적서.txt",
                       "destination": "C:/work/1월자료/견적서.txt"}},
    ):
        driver = _driver(
            [decision, {"action": "complete", "answer": "옮길 파일을 다시 알려 주세요."}],
            declared_plan=None, ceiling=PC_REQUEST_SCOPE_TOOLS["files"],
        )
        answer = asyncio.run(driver.next_step(_context("견적서를 그 폴더로 옮겨 줘"), object()))
        assert driver.scope_state["claim"]["admitted"] == "none"
        assert driver.scope_state["claim"]["requested"] == "files_write"
        assert driver.pc_outcome == "forbidden"
        assert answer.answer == PC_WRITE_SCOPE_MISMATCH_ANSWER
        assert "권한이 없어요" not in answer.answer


def test_read_plan_without_write_grant_keeps_the_permission_refusal():
    driver = _driver(
        [{"action": "tool", "tool_id": PC_MOVE_FILE_TOOL_ID,
          "arguments": {"path": "C:/work/견적서.txt",
                        "destination": "C:/work/1월자료/견적서.txt"}},
         {"action": "complete", "answer": "옮길 파일을 다시 알려 주세요."}],
        declared_plan=None, ceiling=PC_REQUEST_SCOPE_TOOLS["files"], allow_writes=False,
    )
    answer = asyncio.run(driver.next_step(_context("견적서를 그 폴더로 옮겨 줘"), object()))
    assert driver.scope_state["claim"]["admitted"] == "none"
    assert driver.pc_outcome == "forbidden"
    assert answer.answer == "이 PC 작업을 할 권한이 없어요."
