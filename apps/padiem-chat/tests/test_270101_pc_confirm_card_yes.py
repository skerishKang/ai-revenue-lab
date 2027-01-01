"""A2UI 확인 카드에 대한 '네'와 그 밖의 답이 PC 파일 변경을 어떻게 다루는지 본다.

채팅 길, 엔진 프로세스, 저장소, PC 대역을 실제로 이어 돌린다. 모델과 PC만 가짜다.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from _support.pc_change_rig import BEFORE, Changing, DONE, FILE, step

pytestmark = pytest.mark.no_model
REQUEST = "보고서 폴더에 메모.txt 저장해줘"
UNTOUCHED = {"메모.txt": BEFORE}


def card(text):
    return '```a2ui\n{"card":"confirm","text":%s}\n```' % json.dumps(text, ensure_ascii=False)


def play(pc, first_text, reply):
    """카드나 글에 답하는 한 차례를 실제 길로 보낸다."""
    async def go():
        async with pc.running():
            pc.text, pc.talks = first_text, True
            _said, first = await pc.ask(REQUEST)
            pc.talks = False
            return await pc.ask(reply, first["conversation_id"])

    return asyncio.run(asyncio.wait_for(go(), 120))


def test_write_confirm_card_yes_allows_only_the_card_and_request_folder(monkeypatch, tmp_path):
    """① 저장 카드의 '네'는 files_write를 허락하고 카드와 처음 부탁의 대상을 지킨다."""
    pc = Changing(monkeypatch, tmp_path, "write", [step("write"), DONE, DONE, DONE])
    said, last = play(pc, card(f"`{FILE}` 파일을 저장할까요?"), "네")
    assert last["turn_status"] == "complete"
    assert (pc.folder(), len(pc.saved)) == ({"메모.txt": "새 글"}, 1)
    assert pc.offered[-1] == ["files_write"]
    assert [scope["admitted"] for scope in pc.scopes()] == ["files_write"]


def test_write_confirm_card_yes_does_not_cover_another_file(monkeypatch, tmp_path):
    """① 카드와 처음 부탁이 가리키지 않은 파일은 카드의 '네'로 바꾸지 않는다."""
    pc = Changing(monkeypatch, tmp_path, "write", [
        step("write", path=FILE.replace("메모.txt", "다른 글.txt"), content="새 글"), DONE, DONE])
    out = play(pc, card(f"`{FILE}` 파일을 저장할까요?"), "네")
    assert (pc.folder(), pc.saved) == (UNTOUCHED, [])
    assert out[1]["turn_status"] == "needs_confirmation"


def test_plain_text_server_question_yes_still_writes(monkeypatch, tmp_path):
    """② 카드 없이 글로 물은 서버 질문의 '네'는 전처럼 그 일을 한다."""
    pc = Changing(monkeypatch, tmp_path, "write", [step("write"), step("write"), DONE, DONE])

    async def go():
        async with pc.running():
            said, asked = await pc.ask(REQUEST)
            assert (asked["turn_status"], said.splitlines()[0].endswith("저장할까요?")) == (
                "needs_confirmation", True)
            said2, last = await pc.ask("네", asked["conversation_id"])
            return said2, last

    said, last = asyncio.run(asyncio.wait_for(go(), 120))
    assert last["turn_status"] == "complete"
    assert (pc.folder(), len(pc.saved)) == ({"메모.txt": "새 글"}, 1)


def test_confirm_card_no_changes_nothing(monkeypatch, tmp_path):
    """③ 저장 카드에 '아니요'라고 답하면 아무것도 바꾸지 않는다."""
    pc = Changing(monkeypatch, tmp_path, "write", [step("write"), DONE, DONE])
    _said, last = play(pc, card(f"`{FILE}` 파일을 저장할까요?"), "아니요")
    assert (pc.folder(), pc.saved) == (UNTOUCHED, [])
    assert last["turn_status"] != "complete"


def test_read_confirm_card_yes_does_not_allow_writing(monkeypatch, tmp_path):
    """④ 읽기를 묻는 카드의 '네'는 쓰기를 허락하지 않는다."""
    pc = Changing(monkeypatch, tmp_path, "write", [step("write"), DONE, DONE])
    _said, last = play(pc, card("보고서 폴더의 파일 목록을 볼까요?"), "네")
    assert (pc.folder(), pc.saved) == (UNTOUCHED, [])
    assert "files_write" not in pc.offered[-1]
    assert (pc.scopes(), last.get("done")) == ([], True)


def test_yes_without_a_previous_question_does_not_write(monkeypatch, tmp_path):
    """⑤ 앞 글에 질문이 없을 때의 '네'는 쓰기를 허락하지 않는다."""
    pc = Changing(monkeypatch, tmp_path, "write", [step("write"), DONE, DONE])

    async def go():
        async with pc.running():
            return await pc.ask("네")

    said, last = asyncio.run(asyncio.wait_for(go(), 120))
    assert (pc.folder(), pc.saved) == (UNTOUCHED, [])
    assert last["turn_status"] != "complete" and "저장할까요?" in said


def test_save_confirm_card_yes_does_not_allow_deleting(monkeypatch, tmp_path):
    """⑥ 저장 카드의 '네'는 지우기를 허락하지 않는다."""
    pc = Changing(monkeypatch, tmp_path, "write", [step("delete"), DONE, DONE])
    _said, last = play(pc, card(f"`{FILE}` 파일을 저장할까요?"), "네")
    assert (pc.folder(), pc.saved) == (UNTOUCHED, [])
    assert last["turn_status"] == "needs_confirmation"


def test_confirm_card_two_turns_back_does_not_allow_writing(monkeypatch, tmp_path):
    """⑦ 카드가 두 번 전 글에 있을 때의 '네'는 쓰기를 허락하지 않는다."""
    pc = Changing(monkeypatch, tmp_path, "write", [step("write"), DONE, DONE])
    out = {}

    async def go():
        async with pc.running():
            pc.text, pc.talks = card(f"`{FILE}` 파일을 저장할까요?"), True
            _said, first = await pc.ask(REQUEST)
            chat = first["conversation_id"]
            pc.text = "목록을 보여 드렸습니다."
            _said2, second = await pc.ask("고마워. 다음은?", chat)
            pc.talks = False
            said, last = await pc.ask("네", chat)
            out["said"], out["last"] = said, last

    asyncio.run(asyncio.wait_for(go(), 120))
    assert (pc.folder(), pc.saved) == (UNTOUCHED, [])
    assert out["last"]["turn_status"] != "complete"
