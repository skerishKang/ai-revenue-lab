"""폴더 만들기는 모델이 고르고, 서버가 물은 질문에 "네"라고 답한 뒤에만 한 번 한다.

채팅 길, 엔진 프로세스, 저장소, PC로 보내는 명령이 실제 것이다.
"""
from __future__ import annotations

import asyncio

import pytest

from _support.external_ai_rig import FOLDER
from _support.pc_change_rig import BEFORE, Changing, DESK, DONE, LAPTOP, step, asked_then_yes
from _support.pc_owner_crosscheck import verified_4139_owner  # noqa: F401
from app.chat_pc_drive import CHAT_PC_TOOL_DEFINITIONS, pc_tools_for_turn

pytestmark = pytest.mark.no_model
UNTOUCHED = {"메모.txt": BEFORE}
MADE = {**UNTOUCHED, "새폴더": None}
#: 저장·작성 같은 말도, 경로도 없이 부탁한다.
SAYINGS = ["새폴더라는 폴더 하나 만들어줘", "거기에 새폴더 폴더를 생성해 줄래?", "please create a folder called 새폴더"]


def play(monkeypatch, tmp_path, scene, *, steps=None):
    pc = Changing(monkeypatch, tmp_path, "mkdir", steps or asked_then_yes("mkdir"))

    async def go():
        async with pc.running():
            return await scene(pc)

    return pc, asyncio.run(asyncio.wait_for(go(), 120))


@pytest.mark.parametrize("saying", SAYINGS)
def test_a_plain_request_is_asked_first_and_made_once(monkeypatch, tmp_path, saying):
    async def scene(pc):
        asked, last = await pc.ask(saying)
        assert (pc.folder(), pc.saved) == (UNTOUCHED, []), "묻기만 하고 아무것도 하지 않는다"
        chat = last["conversation_id"]
        said, done = await pc.ask("네", chat)
        first = pc.folder(), len(pc.saved)
        await pc.ask("네", chat)
        return asked, last, said, done, first

    pc, (asked, last, said, done, first) = play(monkeypatch, tmp_path, scene)
    assert last["turn_status"] == "needs_confirmation"
    assert asked.endswith(f"`{FOLDER}/새폴더` 폴더를 만들까요?"), "어디에 만드는지 보여 준다"
    assert (done["turn_status"], said.splitlines()[0]) == ("complete", "했습니다.")
    assert first == (MADE, 1)
    assert (pc.folder(), len(pc.saved), pc.went_to()) == (MADE, 1, [DESK]), "두 번째 네는 아무 일도 하지 않는다"


@pytest.mark.parametrize("reply", ["아니요", "다음에 하자"])
def test_without_a_yes_nothing_is_made(monkeypatch, tmp_path, reply):
    async def scene(pc):
        _asked, last = await pc.ask(SAYINGS[0])
        await pc.ask(reply, last["conversation_id"])

    pc, _ = play(monkeypatch, tmp_path, scene)
    assert (pc.folder(), pc.saved) == (UNTOUCHED, [])


def test_a_yes_does_not_cover_another_folder(monkeypatch, tmp_path):
    async def scene(pc):
        _asked, last = await pc.ask(SAYINGS[0])
        return await pc.ask("네", last["conversation_id"])

    pc, (said, last) = play(monkeypatch, tmp_path, scene, steps=[
        step("mkdir"), DONE, step("mkdir", path=FOLDER + "/다른폴더"), DONE])
    assert last["turn_status"] == "needs_confirmation" and "만들까요?" in said
    assert (pc.folder(), pc.saved) == (UNTOUCHED, [])


def test_the_yes_stays_on_the_pc_that_was_asked_about(monkeypatch, tmp_path):
    async def scene(pc):
        _asked, last = await pc.ask(SAYINGS[0])
        return await pc.ask("네", last["conversation_id"], device_id=LAPTOP)

    pc, (_said, last) = play(monkeypatch, tmp_path, scene)
    assert last["turn_status"] == "complete" and pc.went_to() == [DESK]


@pytest.mark.parametrize("question", ["커피 이야기나 하자", "폴더에 뭐가 있는지 알려 줘"])
def test_a_folder_the_member_never_asked_for_is_not_made(monkeypatch, tmp_path, question):
    """모델이 잘못 골라도 엔진이 회원의 말과 견주어 먼저 묻는다."""
    pc, (_said, last) = play(monkeypatch, tmp_path, lambda pc: pc.ask(question))
    assert last["turn_status"] == "needs_confirmation"
    assert (pc.folder(), pc.saved) == (UNTOUCHED, [])


def test_the_model_always_gets_the_one_tool_that_changes_files():
    reads = [tool.name for tool in CHAT_PC_TOOL_DEFINITIONS]
    for text in ("폴더 만들어줘", "커피 이야기나 하자", "", None):
        assert [tool.name for tool in pc_tools_for_turn(text)] == [*reads, "files_write"], text
    assert "folder" in pc_tools_for_turn("")[-1].description


def test_a_turn_that_says_not_to_change_anything_keeps_only_the_read_tools():
    for text in ("어떤 파일도 변경하지 않습니다. 목록만 보여줘", "Do not delete anything, just list the files."):
        assert pc_tools_for_turn(text) == CHAT_PC_TOOL_DEFINITIONS, text
