"""첫 모델이 드라이브 보기와 폴더 목록 보기를 헷갈려도 이름만 보는 PC 차례는 막히지 않는다."""
from __future__ import annotations

import asyncio
import contextlib

import pytest

from _support.engine_over_loopback import CHOSEN, OTHER, STRANGERS, Turn, link
from _support.pc_owner_crosscheck import verified_4139_owner  # noqa: F401
from app.chat_pc_errors import ChatPCDriveError
from padiem_ai_core.pc_work_failure import PC_WORK_FAILURE_ANSWERS

ASK = "내 PC의 D드라이브 목록 보여줘"
WRONG = "PC를 먼저 확인해 주세요."
FOUND = "D드라이브에는 견적서.xlsx가 있습니다."
CHOICES = ["query_drives", "files_list"]


def tool(tool_id, plan=None, **arguments):
    return {**({"plan": plan} if plan else {}), "action": "tool", "tool_id": "claw.pc." + tool_id, "arguments": arguments}


def complete(answer, **more):
    return {"action": "complete", "answer": answer, **more}


def run(turn, *asked):
    async def go():
        async with turn.running():
            return [await turn.ask(**one) for one in asked]

    try:
        return asyncio.run(asyncio.wait_for(go(), timeout=90))
    finally:
        print(turn.engine_log if hasattr(turn, "engine_log") else "")


@pytest.mark.no_model
@pytest.mark.parametrize("first_choice", CHOICES)
@pytest.mark.parametrize("steps, commands", [
    ([tool("list_files", "files_list", path="D:")], ["list"]),
    ([tool("query_drives", "query_drives")], ["drives"]),
    ([tool("query_drives", "query_drives"), tool("list_files", path="D:")], ["drives", "list"]),
    ([tool("list_files", path="D:"), tool("query_drives")], ["list", "drives"]),
], ids=["list", "drives", "drives-then-list", "list-then-drives"])
def test_either_first_choice_shows_drives_and_folders(monkeypatch, tmp_path, first_choice, steps, commands):
    turn = Turn(monkeypatch, tmp_path, steps=[*steps, complete(FOUND)])
    [result] = run(turn, dict(text=ASK, first_choice=first_choice))
    assert result[0] == FOUND
    assert (result.turn_status, result.pc_outcome) == ("complete", "completed")
    assert turn.commands == [(kind, CHOSEN) for kind in commands]
    assert turn.runs() == [("pc_files_query", "completed")]
    seen = turn.prompts[-1]
    assert ("견적서.xlsx" in seen) == ("list" in commands) and ("D:" in seen.split("Verified tool")[-1])
    [scope] = turn.scopes()
    assert (scope["requested"], scope["admitted"], scope["ops"]) == ("files_list", "files_list", ["list", "search_name"])


BEYOND = [
    tool("read_file", "files", path="D:/a.txt"), tool("read_file_chunk", "files", path="D:/a.txt", offset=0),
    tool("search_contents", "files", query="비밀"),
    tool("write_file", "files_write", path="D:/a.txt", content="x"),
    tool("edit_file", "files_edit", path="D:/a.txt", old_text="a", new_text="b"),
    tool("move_file", "files_write", path="D:/a.txt", destination="D:/b.txt"),
    tool("delete_file", "files_write", path="D:/a.txt"), tool("mkdir", "files_write", path="D:/new"),
    tool("browser_open", "browser", url="https://example.com/"),
    tool("start_job", "files", operation={"op": "read", "path": "D:/a.txt"}),
    tool("start_job", "files_write", operation={"op": "delete", "path": "D:/a.txt"}),
    tool("batch", "files", operations=[{"op": "read_chunk", "path": "D:/a.txt", "offset": 0}], stop_on_error=True),
    tool("shell", path="D:/a.txt"), tool("read_file", "files_list", path="D:/a.txt"),
]


@pytest.mark.no_model
@pytest.mark.parametrize("first_choice", CHOICES)
def test_a_names_turn_never_opens_changes_or_runs_anything(monkeypatch, tmp_path, first_choice):
    said = [complete(WRONG), complete(WRONG, needs_info=True), complete("작업을 완료했습니다.")]
    turn = Turn(monkeypatch, tmp_path, steps=[
        step for at, beyond in enumerate(BEYOND) for step in (beyond, said[at % len(said)])])
    results = run(turn, *[dict(text=ASK, first_choice=first_choice) for _ in BEYOND])
    assert turn.commands == []
    for step, result in zip(BEYOND, results, strict=True):
        assert result[0] in ("이 PC 작업을 할 권한이 없어요.", PC_WORK_FAILURE_ANSWERS["step_invalid"]), step
        assert result.turn_status == "failed", step
    assert turn.runs() == [("pc_files_query", "failed")] * len(BEYOND)
    assert {scope["admitted"] for scope in turn.scopes()} <= {"none", "files_list"}


@pytest.mark.no_model
def test_the_folder_and_the_pc_are_still_checked(monkeypatch, tmp_path):
    turn = Turn(monkeypatch, tmp_path, steps=[tool("list_files", "files_list", path="C:/Users"), complete("못 봤습니다.")])
    [result] = run(turn, dict(text="C드라이브 보여줘", first_choice="query_drives"))
    assert turn.commands == [] and "stage=pc_files_path_invalid" in turn.engine_log
    assert "허용된 폴더 밖" in result[0] and result.turn_status == "failed"
    assert turn.runs() == [("pc_files_query", "failed")] and turn.answers() == [result[0]]


@pytest.mark.no_model
@pytest.mark.parametrize("steps", [[tool("list_files", "files_list", path="D:")], [tool("query_drives", "query_drives")]],
                         ids=["list", "drives"])
@pytest.mark.parametrize("chosen", [STRANGERS, None], ids=["somebody-elses", "none-chosen-of-two"])
def test_a_pc_that_is_not_this_members_choice_gets_nothing(monkeypatch, tmp_path, steps, chosen):
    turn = Turn(monkeypatch, tmp_path, steps=[*steps, complete("못 봤습니다.")], chosen=chosen,
                links=[link(CHOSEN), link(OTHER), link(STRANGERS, owner="usr-somebody-else")])
    with contextlib.suppress(ChatPCDriveError):
        [result] = run(turn, dict(text=ASK, first_choice="query_drives"))
    assert turn.commands == []
    assert [status for _action, status in turn.runs()] != ["pending"]


@pytest.mark.no_model
def test_asking_again_after_a_wrong_answer_works(monkeypatch, tmp_path):
    turn = Turn(monkeypatch, tmp_path, steps=[
        tool("read_file", "files", path="D:/a.txt"), complete(WRONG),
        tool("list_files", "files_list", path="D:"), complete(FOUND)])

    async def go():
        async with turn.running():
            blocked = await turn.ask(ASK, first_choice="query_drives")
            return blocked, await turn.ask(ASK, first_choice="query_drives", conversation_id=blocked[1],
                                           transcript=f"user: {ASK}\nassistant: {WRONG}")

    blocked, again = asyncio.run(asyncio.wait_for(go(), timeout=90))
    assert WRONG not in blocked[0] and again[0] == FOUND and again[1] == blocked[1]
    assert turn.commands == [("list", CHOSEN)]
    assert [status for _action, status in turn.runs()] == ["failed", "completed"]
    assert WRONG in turn.prompts[2] and "already chosen" in turn.prompts[2]


@pytest.mark.no_model
def test_an_answer_that_needed_no_command_is_saved_and_ends_its_run(monkeypatch, tmp_path):
    turn = Turn(monkeypatch, tmp_path, steps=[complete("어떤 드라이브를 볼까요?")] * 2)
    [result] = run(turn, dict(text="내 PC에서 뭘 볼 수 있어?", first_choice="files_list"))
    assert (result[0], turn.commands) == ("어떤 드라이브를 볼까요?", [])
    assert turn.answers() == [result[0]] and turn.runs() == [("pc_files_query", "completed")]
