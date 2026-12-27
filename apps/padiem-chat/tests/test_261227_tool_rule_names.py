"""도구 규칙에 적힌 도구 이름은 그 차례에 실제로 건넨 도구의 이름이다."""
from __future__ import annotations

import re

import pytest

from app.b14_client import _execution_request
from app.chat_connector_tools import CONNECTOR_TOOL_DECLARATIONS
from app.chat_file_first import WEB_SEARCH_TOOL
from app.chat_pc_drive import CHAT_PC_TOOL_DEFINITIONS, pc_tools_for_turn
from app.model_first import pc_tools_for_context
from app.task_modes import get_task_mode


def rule_four(tools) -> str:
    request = _execution_request(
        [{"role": "user", "content": "질문"}], skill=get_task_mode(), model="test/route",
        required_capabilities=("chat",), additional_system_context=None, tools=tuple(tools))
    [line] = [line for line in request.additional_system_context.splitlines() if line.startswith("4. ")]
    assert "{" not in request.additional_system_context
    return line


@pytest.mark.parametrize("tools", [
    CHAT_PC_TOOL_DEFINITIONS,
    pc_tools_for_turn("안녕"),
    pc_tools_for_turn("내 PC 메모.txt에서 가를 나로 고쳐 줘"),
])
def test_the_rule_names_exactly_the_file_tools_this_turn_offers(tools):
    offered = {tool.name for tool in tools}
    named = set(re.findall(r"\b(?:files\w*|pc_\w+)", rule_four(tools).split(" use ", 1)[1]))
    assert named - {"files"} == {name for name in offered if name.startswith("files_")}
    assert " files to find and read" in rule_four(tools)


def test_an_edit_turn_really_offers_the_edit_tool():
    assert "files_edit to change part" in rule_four(pc_tools_for_turn("내 PC 메모.txt에서 가를 나로 고쳐 줘"))
    assert "files_edit" not in rule_four(pc_tools_for_turn("안녕"))


@pytest.mark.parametrize("tools", [CONNECTOR_TOOL_DECLARATIONS, (WEB_SEARCH_TOOL,)])
def test_a_turn_without_pc_tools_names_no_file_tool(tools):
    assert rule_four(tools) == "4. One step at a time: one job per tool call."


@pytest.mark.parametrize("tools", [
    CHAT_PC_TOOL_DEFINITIONS,
    pc_tools_for_turn("파일을 바꾸지 마"),
    pc_tools_for_context({"pc_tools": {"allowed_scopes": ["files_list", "files", "files_write"],
                                       "device_id": "dev_a"}}, "작은메모.txt 읽어 줘"),
    pc_tools_for_context({"pc_tools": {"allowed_scopes": ["files_list", "files"],
                                       "device_id": "dev_a"}}, "견적서를 그 폴더로 옮겨 줘"),
])
def test_a_turn_without_files_write_never_mentions_it(tools):
    assert "files_write" not in {tool.name for tool in tools}
    text = rule_four(tools) + "\n" + "\n".join(tool.description for tool in tools)
    assert "files_write" not in text


@pytest.mark.parametrize("tools", [
    pc_tools_for_turn("견적서를 그 폴더로 옮겨 줘"),
    pc_tools_for_context({"pc_tools": {"allowed_scopes": ["files_list", "files", "files_write"],
                                       "device_id": "dev_a"}}, "견적서를 그 폴더로 옮겨 줘"),
])
def test_a_write_turn_keeps_the_main_read_descriptions(tools):
    assert "files_write" in {tool.name for tool in tools}
    descriptions = {tool.name: tool.description for tool in tools}
    assert descriptions["files_list"] == (
        "List the files and folders inside one drive or one folder on the "
        "user's verified PC when the user only asks what is there."
    )
    assert descriptions["files"] == (
        "Find, list or read text files on the user's verified PC when the "
        "user asks about a file's content."
    )
    assert "choose files_write" not in rule_four(tools)
    assert "files_list to see what is in a folder" in rule_four(tools)
    assert "files to find and read files" in rule_four(tools)
