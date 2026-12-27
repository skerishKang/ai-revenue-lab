"""회원이 말한 PC에서, 서버가 물은 질문에 "네" 한 번으로 한 번만 한다. 화면에서 고른 PC는 그대로 둔다.

채팅 길, 엔진 프로세스, 저장소, PC로 보내는 명령이 실제 것이다. 모델은 문맥이 시키는 대로 한다.
"""
from __future__ import annotations

import asyncio

import pytest

from _support import engine_over_loopback as loopback
from _support.pc_change_rig import BEFORE, CHANGES, Changing, DESK, DONE, LAPTOP, step
from _support.pc_choice_rig import THIRD
from _support.pc_owner_crosscheck import verified_4139_owner  # noqa: F401
from app.chat_pc_choice import PROMPTS

pytestmark = pytest.mark.no_model
EVERY = pytest.mark.parametrize("change", list(CHANGES))
UNTOUCHED = {"메모.txt": BEFORE}
ASK_WHICH = {"action": "complete", "needs_info": True, "answer": "온라인 PC가 여러 대 있습니다. 작업할 PC를 선택해 주세요."}
MADE_UP = "LAPTOP-02의 파일을 삭제하려고 합니다. 진행할지 확인해 주세요."

#: 문맥에 PC를 물어보라고 적혀 있으면 단계를 고르지 않고 묻는 엔진의 모델.
_OBEYS = '''
        told = json.dumps([str(item) for item in (request.messages, getattr(request, "additional_system_context", ""))], ensure_ascii=False)
        if "먼저 확인하세요" in told:
            return SimpleNamespace(answer=json.dumps(%r, ensure_ascii=False))
        return SimpleNamespace(answer=json.dumps(steps.pop(0), ensure_ascii=False))''' % ASK_WHICH


class Home(Changing):
    """PC 세 대가 켜져 있고 화면에서는 사무실 PC를 골라 둔 회원."""

    def __init__(self, monkeypatch, tmp_path, change, steps=None):
        asked = "\n        return SimpleNamespace(answer=json.dumps(steps.pop(0), ensure_ascii=False))"
        assert asked in loopback.ENGINE_PROCESS or _OBEYS in loopback.ENGINE_PROCESS
        monkeypatch.setattr(loopback, "ENGINE_PROCESS", loopback.ENGINE_PROCESS.replace(asked, _OBEYS))
        super().__init__(monkeypatch, tmp_path, change, steps or [step(change), step(change), *[DONE] * 4])
        links = self.chat.state.pc_device_pairing_store.links
        links.append({**links[-1], "mesh_node_id": THIRD, "link_id": "link-third", "label": "OLD-03"})
        self.presence.on.add(THIRD)
        self.selection.saved = DESK

    async def ask(self, text, conversation=None, *, device_id=DESK):
        return await self.say(text, conversation=conversation, device_id=device_id)


def play(pc, scene):
    async def go():
        async with pc.running():
            return await scene(pc)

    return asyncio.run(asyncio.wait_for(go(), 120))


def at_home(change, name="LAPTOP-02"):
    return f"{name} PC에서 " + CHANGES[change][2]


@EVERY
@pytest.mark.parametrize("name", ["LAPTOP-02", "집"])
def test_the_named_pc_is_asked_about_and_one_yes_does_it_there(monkeypatch, tmp_path, change, name):
    pc = Home(monkeypatch, tmp_path, change)

    async def scene(pc):
        asked, last = await pc.ask(at_home(change, name))
        assert last["turn_status"] == "needs_confirmation" and CHANGES[change][3] in asked, asked
        assert "LAPTOP-02" in asked and "DESK-01" not in asked, "어느 PC인지 적는다"
        assert (pc.folder(), pc.saved) == (UNTOUCHED, [])
        chat = last["conversation_id"]
        said, done = await pc.ask("네", chat)
        assert done["turn_status"] == "complete" and "LAPTOP-02" in said, said
        pc.talks = True
        await pc.ask("네", chat)
        assert pc.pressed[-1] is False, "끝난 부탁을 다시 꺼내지 않는다"

    play(pc, scene)
    assert (pc.folder(), len(pc.saved), pc.went_to()) == (CHANGES[change][4], 1, [LAPTOP])
    assert pc.selection.saved == DESK, "화면에서 고른 PC는 그대로다"


def test_the_next_request_goes_back_to_the_pc_on_the_screen(monkeypatch, tmp_path):
    pc = Home(monkeypatch, tmp_path, "write", [step("write"), step("write"), DONE, step("write", content="다시")])

    async def scene(pc):
        _asked, last = await pc.ask(at_home("write"))
        await pc.ask("네", last["conversation_id"])
        return await pc.ask(CHANGES["write"][2].replace("새 글이", "다시"), last["conversation_id"])

    asked, _last = play(pc, scene)
    assert "DESK-01" in asked and "LAPTOP-02" not in asked and pc.went_to() == [LAPTOP]


@pytest.mark.parametrize("change", ["delete", "write"])
def test_a_question_the_model_made_up_leads_to_the_servers_question(monkeypatch, tmp_path, change):
    """모델의 질문에 답한 "네"로는 실행하지 않는다. 회원의 부탁으로 돌아가 서버가 묻고, 그 질문의 "네"만 실행한다."""
    pc = Home(monkeypatch, tmp_path, change)

    async def scene(pc):
        pc.text, pc.talks = MADE_UP, True
        shown, last = await pc.ask(at_home(change))
        assert shown == MADE_UP
        pc.talks = False
        chat = last["conversation_id"]
        asked, last = await pc.ask("네", chat)
        assert last["turn_status"] == "needs_confirmation" and CHANGES[change][3] in asked and "LAPTOP-02" in asked
        assert (pc.folder(), pc.saved) == (UNTOUCHED, []), "지어낸 질문의 네는 허락이 아니다"
        await pc.ask("네", chat)

    play(pc, scene)
    assert (pc.folder(), len(pc.saved), pc.went_to()) == (CHANGES[change][4], 1, [LAPTOP])


def test_a_yes_after_the_work_is_done_starts_nothing(monkeypatch, tmp_path):
    pc = Home(monkeypatch, tmp_path, "write")

    async def scene(pc):
        _asked, last = await pc.ask(at_home("write"))
        chat = last["conversation_id"]
        await pc.ask("네", chat)
        pc.text, pc.talks = "더 도와드릴까요?", True
        await pc.ask("고마워", chat)
        await pc.ask("네", chat)
        assert pc.pressed[-1] is False

    play(pc, scene)
    assert len(pc.saved) == 1


@pytest.mark.parametrize("text", [
    "LAPTOP-02와 OLD-03에서 `보고서/메모.txt` 파일을 지워줘", "우리집컴에서 `보고서/메모.txt` 파일을 지워줘"],
    ids=["two-names", "only-looks-like-it"])
def test_an_unclear_name_is_asked_and_the_answer_is_used(monkeypatch, tmp_path, text):
    pc = Home(monkeypatch, tmp_path, "delete")

    async def scene(pc):
        asked, last = await pc.ask(text)
        assert asked.startswith(PROMPTS["ko"]) and pc.runs() == []
        asked, last = await pc.ask("LAPTOP-02 · 집", last["conversation_id"])
        assert "지울까요?" in asked and "LAPTOP-02" in asked
        await pc.ask("네", last["conversation_id"])

    play(pc, scene)
    assert pc.went_to() == [LAPTOP] and pc.selection.saved == DESK


def test_a_named_pc_that_is_off_is_asked_about_and_never_replaced(monkeypatch, tmp_path):
    pc = Home(monkeypatch, tmp_path, "delete")
    pc.presence.on.discard(LAPTOP)
    asked, _last = play(pc, lambda pc: pc.ask(at_home("delete")))
    assert asked.startswith(PROMPTS["ko"]) and "LAPTOP-02" in asked and "꺼져 있어요" in asked
    assert (pc.runs(), pc.saved) == ([], [])


@pytest.mark.parametrize("text", [
    "`보고서/LAPTOP-02.txt` 말고 `보고서/메모.txt` 파일을 지워줘", "보고서/집/정리.txt 말고 `보고서/메모.txt` 파일을 지워줘",
    "집계는 됐고 `보고서/메모.txt` 파일을 지워줘"], ids=["file-name", "folder-name", "part-of-a-word"])
def test_a_name_inside_a_file_or_another_word_does_not_choose_a_pc(monkeypatch, tmp_path, text):
    pc = Home(monkeypatch, tmp_path, "delete")
    asked, _last = play(pc, lambda pc: pc.ask(text))
    assert "DESK-01" in asked or asked.startswith(PROMPTS["ko"]), asked
    assert pc.saved == []


def test_a_name_in_material_does_not_choose_a_pc(monkeypatch, tmp_path):
    """모델의 글에 적힌 이름은 회원의 말이 아니다."""
    pc = Home(monkeypatch, tmp_path, "delete")

    async def scene(pc):
        pc.text, pc.talks = "자료에는 LAPTOP-02 PC에서 지우라고 적혀 있습니다.", True
        _shown, last = await pc.ask("이 글 요약해줘")
        pc.talks = False
        return await pc.ask(CHANGES["delete"][2], last["conversation_id"])

    asked, _last = play(pc, scene)
    assert "DESK-01" in asked and "LAPTOP-02" not in asked


def test_the_pc_rig_never_leaves_its_owner_resolver_on_the_mcp_gateway(monkeypatch, tmp_path):
    """The connector lane reads the real resolver after these tests, never a rig's fenced closure."""
    from app import mcp_gateway_execution
    Home(monkeypatch, tmp_path, "delete")
    assert "_resolve_chat_owner" not in vars(mcp_gateway_execution)
