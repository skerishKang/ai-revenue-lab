"""도구 규칙에 적힌 도구 이름은 그 차례에 실제로 건넨 도구의 이름이다."""
from __future__ import annotations

import re

import pytest

from app.b14_client import _execution_request
from app.chat_connector_tools import CONNECTOR_TOOL_DECLARATIONS
from app.chat_file_first import WEB_SEARCH_TOOL
from app.chat_pc_drive import CHAT_PC_TOOL_DEFINITIONS, pc_tools_for_turn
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


def test_a_turn_without_pc_tools_names_no_file_tool():
    assert rule_four(CONNECTOR_TOOL_DECLARATIONS) == "4. One step at a time: one job per tool call."

def test_a_turn_with_only_web_search_has_no_tool_rules():
    request = _execution_request(
        [{"role": "user", "content": "질문"}], skill=get_task_mode(), model="test/route",
        required_capabilities=("chat",), additional_system_context=None, tools=(WEB_SEARCH_TOOL,))
    assert request.additional_system_context is None
