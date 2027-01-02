"""A refused PC tool leaves one line in the service log, with closed names only."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from kagent.pc_query_adapter import (
    PC_CHAT_WRITE_TOOL_IDS, PC_READ_FILE_TOOL_ID, PC_SEARCH_CONTENT_TOOL_ID,
    StructuredPCQueryStepDriver, pc_query_authorization,
)
from padiem_ai_core._pc_core_invoke import pc_refusal_log, pc_step_admitted
from padiem_ai_core.tool_runtime import ToolHandlerError

from app.pc_file_refusal import _pc_observing_handler

SECRET_PATH = "D:/작업/비밀 견적.docx"


def _run(decision, capsys):
    async def select_step(**_kwargs):
        return {"action": "complete", "answer": "읽지 못했어요."} if select_step.asked else _first()

    def _first():
        select_step.asked = True
        return decision

    select_step.asked = False
    driver = StructuredPCQueryStepDriver(select_step=select_step)
    driver.configure_request_scope(
        pc_query_authorization("padiem-chat", SimpleNamespace(runtime_profile=SimpleNamespace(id="agent"))),
        ceiling_tool_ids=PC_CHAT_WRITE_TOOL_IDS, declared_plan="files_write")

    class Context:
        input_text = "저장해 줘"

        async def resolve_tool_results(self):
            return ()

    asyncio.run(driver.next_step(Context(), None))
    return [line for line in capsys.readouterr().out.splitlines() if line.startswith("pc_tool_refused ")]


@pytest.mark.parametrize("tool_id,arguments", [
    (PC_SEARCH_CONTENT_TOOL_ID, {"path": SECRET_PATH}),
    # #10681: the range read opens in the save turn with the read grant, so the
    # outside-the-write-turn example is a background job whose operation is a
    # read the admitted write scope still does not carry.
    ("claw.pc.start_job", {"operation": {"op": "search_content", "query": "견적", "path": SECRET_PATH}}),
])
def test_a_read_outside_the_write_turn_names_the_tool_and_the_step(tool_id, arguments, capsys):
    lines = _run({"action": "tool", "tool_id": tool_id, "arguments": arguments}, capsys)
    assert lines == [f"pc_tool_refused tool={tool_id} code=tool_scope_denied admitted=files_write step=1"]


def test_bad_arguments_are_told_apart_from_permission(capsys):
    lines = _run({"action": "tool", "tool_id": PC_READ_FILE_TOOL_ID,
                  "arguments": {"path": SECRET_PATH, "encoding": "cp949"}}, capsys)
    assert lines == [
        f"pc_tool_refused tool={PC_READ_FILE_TOOL_ID} code=tool_selection_invalid admitted=files_write step=1"]


def test_a_refusal_from_the_pc_lane_is_logged_with_its_code(capsys):
    async def refuse(_arguments):
        raise ToolHandlerError("pc_files_path_invalid", SECRET_PATH)

    async def scene():
        pc_step_admitted("files", 3)
        await _pc_observing_handler(refuse, tool_id=PC_READ_FILE_TOOL_ID)({"path": SECRET_PATH})

    asyncio.run(scene())
    out = capsys.readouterr().out
    assert f"pc_tool_refused tool={PC_READ_FILE_TOOL_ID} code=pc_files_path_invalid admitted=files step=3" in out
    assert "비밀" not in out


def test_unknown_words_are_not_copied_into_the_line(capsys):
    pc_refusal_log(SECRET_PATH, SECRET_PATH, admitted=SECRET_PATH)
    assert capsys.readouterr().out.startswith("pc_tool_refused tool=other code=other admitted=none step=")
