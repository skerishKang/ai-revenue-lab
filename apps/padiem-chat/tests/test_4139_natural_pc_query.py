"""#4139 natural-language PC query lane — detection only.

No live Mesh: these tests pin the conservative detector so ordinary prose
never becomes remote execution while clear PC-state questions do.
"""
import pytest

from app.chat_pc_command import chat_pc_command_for_turn
from app.claw_general_pc_intent import _natural_pc_query_command, _requested_natural_pc_query


def test_natural_pc_query_detects_database_question() -> None:
    ok, command = _requested_natural_pc_query("내 PC에 데이터베이스가 있나?")
    assert ok is True
    assert command is not None
    assert "db" in command.lower() or "*.db" in command


def test_natural_pc_query_detects_hostname_question() -> None:
    ok, command = _requested_natural_pc_query("내 PC hostname 알려줘")
    assert ok is True
    assert command == "hostname.exe"


def test_natural_pc_query_detects_drive_question() -> None:
    ok, command = _requested_natural_pc_query("내 PC에 어떤 드라이브가 있어?")
    assert ok is True
    assert command is not None
    assert "Get-PSDrive" in command and "ConvertTo-Json" in command


def test_natural_pc_query_rejects_backtick_command() -> None:
    ok, command = _requested_natural_pc_query("내 PC에서 `hostname.exe` 실행해줘")
    assert ok is False
    assert command is None


def test_natural_pc_query_rejects_ordinary_prose() -> None:
    ok, command = _requested_natural_pc_query("안녕하세요")
    assert ok is False
    assert command is None


def test_natural_pc_query_rejects_execution_plan_prose() -> None:
    ok, command = _requested_natural_pc_query("내 PC에서 실행 계획을 알려줘")
    assert ok is False
    assert command is None


@pytest.mark.parametrize(("text", "kind"), [
    ("내 PC에 어떤 드라이브가 있어?", "drive"),
    ("내 PC 드라이브 목록 보여줘", "drive"),
    ("내 PC 디스크 용량 알려줘", "drive"),
    ("내 PC D드라이브 용량 얼마나 남았어?", "drive"),
    ("내 PC hostname 알려줘", "host"),
    ("내 PC에 데이터베이스가 있나?", "database"),
])
def test_fixed_natural_pc_queries_keep_their_fixed_command(text, kind) -> None:
    ok, command = _requested_natural_pc_query(text)
    assert ok is True
    assert command == chat_pc_command_for_turn(text)
    if kind == "drive":
        assert command is not None and "Get-PSDrive" in command
    elif kind == "host":
        assert command == "hostname.exe"
    else:
        assert command is not None and "Get-ChildItem" in command


@pytest.mark.parametrize("text", [
    "내 PC의 D드라이브 목록 보여줘",
    "내 PC D: 드라이브에 뭐 있어?",
    "내 컴퓨터 C드라이브 폴더 보여줘",
    "내 PC D:\\작업 폴더 목록 보여줘",
    "내 PC E드라이브에서 엑셀 파일 찾아줘",
    "show me the files on drive D of my pc",
])
def test_drive_contents_questions_fall_through_to_the_pc_path(text) -> None:
    assert _requested_natural_pc_query(text) == (False, None)
    assert _natural_pc_query_command(text) is None
    assert chat_pc_command_for_turn(text) is None


def test_db_letters_inside_another_word_do_not_start_a_database_search() -> None:
    text = "내 PC에서 feedback 찾아줘"
    assert _requested_natural_pc_query(text) == (False, None)
    assert _natural_pc_query_command(text) is None
    assert chat_pc_command_for_turn(text) is None


def test_a_standalone_db_word_still_finds_database_files() -> None:
    ok, command = _requested_natural_pc_query("내 PC에 db 있나?")
    assert ok is True and command is not None and "Get-ChildItem" in command
