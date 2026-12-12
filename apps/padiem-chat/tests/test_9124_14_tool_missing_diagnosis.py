"""#9124-14: a system-session command whose tool is absent is diagnosed.

Fake shell outputs only — no real PC, no live shell. The diagnosis is a
closed reason code ("tool_missing") plus the normalized tool name from the
one known-tools list, with one easy guidance sentence. The original
output is delivered unchanged beside it; any other failure (and any
not-found message naming an unlisted tool) keeps the plain shape.
"""
from __future__ import annotations

import pytest

from app.oracle_mesh_result_projection import _command_result_content
from app.pc_tool_missing_diagnosis import (
    KNOWN_TOOLS,
    TOOL_MISSING_CODE,
    diagnose,
    guidance,
)

PS_EN_RG = (
    "rg : The term 'rg' is not recognized as the name of a cmdlet, function, "
    "script file, or executable program.\r\n"
    "Check the spelling of the name, or if a path was included, verify that "
    "the path is correct and try again.\r\n"
)
PS_KO_RG = (
    "rg : 용어 'rg'이(가) cmdlet, 함수, 스크립트 파일 또는 실행할 수 있는 "
    "프로그램의 이름으로 인식되지 않았습니다.\r\n"
    "이름이 정확한지 확인한 다음 다시 시도하십시오.\r\n"
)
CMD_EN_GH = (
    "'gh' is not recognized as an internal or external command,\r\n"
    "operable program or batch file.\r\n"
)
CMD_KO_RG = "'rg'은(는) 내부 또는 외부 명령, 실행할 수 있는 프로그램 또는 배치 파일이 아닙니다.\r\n"
BASH_RG = "bash: rg: command not found\n"
ZSH_NODE = "zsh: command not found: node\n"


@pytest.mark.parametrize(
    ("output", "tool"),
    [
        (PS_EN_RG, "rg"),
        (PS_KO_RG, "rg"),
        (CMD_EN_GH, "gh"),
        (CMD_KO_RG, "rg"),
        (BASH_RG, "rg"),
        (ZSH_NODE, "node"),
        # A typed .exe name still names the same closed-list tool.
        (
            "The term 'rg.exe' is not recognized as the name of a cmdlet, "
            "function, script file, or executable program.\r\n",
            "rg",
        ),
        # Case typed by the user does not change the verdict.
        (
            "'GIT' is not recognized as an internal or external command,\r\n",
            "git",
        ),
    ],
)
def test_missing_tool_outputs_are_diagnosed(output, tool):
    assert diagnose(output) == (TOOL_MISSING_CODE, tool)
    assert TOOL_MISSING_CODE == "tool_missing"


@pytest.mark.parametrize(
    "output",
    [
        # A different failure of a known tool is not a missing tool.
        "fatal: not a git repository (or any of the parent directories): .git\r\n",
        "rg: ./nonexistent: No such file or directory (os error 2)\n",
        # An unlisted tool stays a plain error.
        "frobnicate : The term 'frobnicate' is not recognized as the name of "
        "a cmdlet, function, script file, or executable program.\r\n",
        "'frobnicate' is not recognized as an internal or external command,\r\n",
        # Plain output that merely mentions a tool proves nothing.
        "rg is ready\r\n",
        "",
    ],
)
def test_other_failures_are_not_diagnosed(output):
    assert diagnose(output) is None


@pytest.mark.parametrize("output", [None, 42, b"rg: command not found"])
def test_non_text_output_is_not_diagnosed(output):
    assert diagnose(output) is None


def test_task_named_tools_are_in_the_one_closed_list():
    for tool in ("gh", "rg", "git", "node", "python"):
        assert tool in KNOWN_TOOLS


def test_guidance_is_one_easy_sentence_without_installing_anything():
    assert guidance("rg") == "PC에 rg가 설치돼 있지 않아요. 설치하거나 다른 방법으로 찾을게요."
    assert guidance("gh") == "PC에 gh가 설치돼 있지 않아요. 설치하거나 다른 방법으로 찾을게요."


def _content(command, exit_code, output):
    wire = {"termination": "exited", "exit_code": exit_code}
    return _command_result_content({"command_text": command}, wire, output)


def test_projection_names_the_diagnosis_and_keeps_the_original_output():
    content = _content("rg --files", 1, PS_EN_RG)
    assert "진단: tool_missing (rg)" in content
    assert "안내: PC에 rg가 설치돼 있지 않아요." in content
    assert "종료 코드: 1" in content
    # The PC's own words survive byte-for-byte between the markers.
    assert PS_EN_RG in content


def test_projection_stays_plain_for_other_failures_and_unknown_tools():
    for command, exit_code, output in (
        ("git status", 128, "fatal: not a git repository\r\n"),
        (
            "frobnicate --help",
            1,
            "frobnicate : The term 'frobnicate' is not recognized as the name "
            "of a cmdlet, function, script file, or executable program.\r\n",
        ),
    ):
        content = _content(command, exit_code, output)
        assert "tool_missing" not in content
        assert output in content
