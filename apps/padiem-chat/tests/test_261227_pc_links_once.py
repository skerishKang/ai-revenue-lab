"""답하기 전에는 연결된 PC 목록을 한 번만 읽고, 실행하기 바로 앞에서는 다시 읽는다."""
from __future__ import annotations

import asyncio

import pytest

from _support.pc_choice_rig import DESK, FOUND, LAPTOP, THIRD, Member
from _support.pc_owner_crosscheck import verified_4139_owner  # noqa: F401
from _support.pc_tool_lanes import event
from _support.turn_save import ANSWER

pytestmark = pytest.mark.no_model
NAMES = {DESK: "DESK-01 · 사무실", LAPTOP: "LAPTOP-02 · 집", THIRD: "OLD-03"}


class Counted(Member):
    """모델에게 묻기 전(``before``)과 그 뒤(``after``)에 목록을 읽은 횟수를 센다."""

    def __init__(self, monkeypatch, tmp_path, *, saved, talks=False):
        super().__init__(monkeypatch, tmp_path, names=NAMES, on=NAMES)
        self.selection.saved = saved
        self.before = self.after = 0
        self.asked_model = False
        self.on_model = lambda: None
        store = self.chat.state.pc_device_pairing_store
        read, choose = store.links_for_owner, self.model.stream_text_auto

        async def links_for_owner(**who):
            if self.asked_model:
                self.after += 1
            else:
                self.before += 1
            return await read(**who)

        async def stream_text_auto(messages, **options):
            self.asked_model = True
            self.on_model()
            if talks:
                yield event(delta_content=ANSWER)
                yield event(done=True)
                return
            async for item in choose(messages, **options):
                yield item

        store.links_for_owner = links_for_owner
        self.model.stream_text_auto = stream_text_auto

    def play(self, text):
        async def go():
            async with self.running():
                return await self.say(text)

        return asyncio.run(asyncio.wait_for(go(), 100))


SAVED = pytest.mark.parametrize("saved", [None, DESK], ids=["no-choice", "chosen-on-screen"])


@SAVED
@pytest.mark.parametrize("text", ["커피 이야기나 하자", "집에 가고 싶다"], ids=["plain", "word-like-a-name"])
def test_an_ordinary_question_reads_the_list_once(monkeypatch, tmp_path, saved, text):
    member = Counted(monkeypatch, tmp_path, saved=saved, talks=True)
    assert member.play(text)[0] == ANSWER
    assert (member.before, member.after) == (1, 0)


@SAVED
def test_a_pc_question_reads_once_to_prepare_and_again_to_run(monkeypatch, tmp_path, saved):
    member = Counted(monkeypatch, tmp_path, saved=saved)
    assert member.play("집 PC의 D드라이브 목록 보여줘")[0] == FOUND
    assert member.before == 1 and member.after >= 2
    assert member.commands == [("list", LAPTOP)]


@SAVED
def test_a_pc_that_went_off_while_the_model_was_thinking_gets_no_command(monkeypatch, tmp_path, saved):
    member = Counted(monkeypatch, tmp_path, saved=saved)
    load = member.presence.load

    async def went_off(*, device_id):
        row = await load(device_id=device_id)
        return {**row, "connected": False} if member.asked_model and device_id == LAPTOP else row

    member.presence.load = went_off
    said, _last = member.play("집 PC의 D드라이브 목록 보여줘")
    assert said != FOUND and member.commands == []


@SAVED
def test_a_pc_unlinked_while_the_model_was_thinking_gets_no_command(monkeypatch, tmp_path, saved):
    member = Counted(monkeypatch, tmp_path, saved=saved)
    links = member.chat.state.pc_device_pairing_store.links
    member.on_model = lambda: links.remove(next(link for link in links if link["mesh_node_id"] == LAPTOP))
    said, _last = member.play("집 PC의 D드라이브 목록 보여줘")
    assert said != FOUND and member.commands == []
