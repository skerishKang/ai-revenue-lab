"""PC가 여러 대 켜져 있고 정해진 PC가 없으면 카드로 묻고, 고른 PC에서 앞의 질문을 한 번 잇는다."""
from __future__ import annotations

import asyncio

import pytest

from _support.pc_choice_rig import DESK, FOUND, LAPTOP, THIRD, Member, buttons, card_of, notes
from _support.pc_owner_crosscheck import verified_4139_owner  # noqa: F401
from app.chat_pc_choice import NO_PC_ON, PROMPTS

pytestmark = pytest.mark.no_model
ASK = "내 PC의 D드라이브 목록 보여줘"
NAMES = {DESK: "DESK-01 · 사무실", LAPTOP: "LAPTOP-02 · 집"}


def play(member, scene):
    async def go():
        async with member.running():
            return await scene(member)

    return asyncio.run(asyncio.wait_for(go(), timeout=120))


def test_the_server_asks_with_its_own_names_then_continues_once(monkeypatch, tmp_path):
    member = Member(monkeypatch, tmp_path, names={**NAMES, THIRD: "OLD-03"}, on=[DESK, LAPTOP], others=["STRANGER-09"])

    async def scene(member):
        asked, first = await member.say(ASK)
        assert asked.startswith(PROMPTS["ko"]) and first["turn_status"] == "needs_confirmation"
        assert sorted(buttons(card_of(asked))) == sorted(NAMES.values())
        assert any("OLD-03" in note for note in notes(card_of(asked))) and "STRANGER" not in asked
        assert member.commands == [] and member.runs() == []
        talk = first["conversation_id"]

        found, done = await member.say(NAMES[LAPTOP], conversation=talk)
        assert (found, done["turn_status"], done["conversation_id"]) == (FOUND, "complete", talk)
        assert member.commands == [("list", LAPTOP)]
        assert member.model.heard[-1][-1] == {"role": "user", "content": ASK}

        again, _ = await member.say("내 PC의 D드라이브 목록 한 번 더 보여줘", conversation=talk)
        assert again == FOUND and member.commands == [("list", LAPTOP)] * 2
        return talk

    play(member, scene)
    assert member.members_words() == [ASK, NAMES[LAPTOP], "내 PC의 D드라이브 목록 한 번 더 보여줘"]
    assert [status for _action, status in member.runs()] == ["completed"] * 2


@pytest.mark.parametrize("together", [False, True], ids=["one-after-another", "at-the-same-time"])
def test_the_same_choice_twice_runs_once(monkeypatch, tmp_path, together):
    member = Member(monkeypatch, tmp_path, names=NAMES, on=NAMES)

    async def scene(member):
        _, first = await member.say(ASK)
        press = dict(text=NAMES[DESK], conversation=first["conversation_id"])
        if together:
            answers = await asyncio.gather(member.say(**press), member.say(**press))
            assert sorted(answer for answer, _ in answers) == sorted([FOUND, "이 선택은 이미 보냈어요. 앞의 결과를 확인해 주세요."])
            assert {last["done"] for _, last in answers} == {True}
        else:
            await member.say(**press)
            answer, _ = await member.say(**press)
            assert "이미 보냈어요" in answer
        # 새로 고친 화면이 같은 글을 다시 보내도 같다.
        await member.say(**press)
        assert member.commands == [("list", DESK)]

    play(member, scene)
    assert len(member.runs()) == 1


@pytest.mark.parametrize("text, saved, device", [
    ("집 PC의 D드라이브 목록 보여줘", None, LAPTOP), ("desk-01 D드라이브 목록 보여줘", None, DESK),
    (ASK, LAPTOP, LAPTOP)], ids=["alias", "machine-name", "chosen-on-screen"])
def test_a_pc_that_is_already_known_is_never_asked_for(monkeypatch, tmp_path, text, saved, device):
    member = Member(monkeypatch, tmp_path, names=NAMES, on=NAMES)
    member.selection.saved = saved

    async def scene(member):
        assert (await member.say(text))[0] == FOUND

    play(member, scene)
    assert member.commands == [("list", device)]


def test_only_one_pc_on_is_used_and_none_on_is_said(monkeypatch, tmp_path):
    member = Member(monkeypatch, tmp_path, names=NAMES, on=[LAPTOP])

    async def scene(member):
        assert (await member.say(ASK))[0] == FOUND
        member.presence.on.clear()
        answer, last = await member.say(ASK)
        assert answer == NO_PC_ON["ko"] and last["turn_status"] != "complete"

    play(member, scene)
    assert member.commands == [("list", LAPTOP)]


@pytest.mark.parametrize("typed", ["STRANGER-09", "NO-SUCH-PC", "PC", "DESK"])
def test_a_name_that_is_not_this_members_pc_runs_nothing(monkeypatch, tmp_path, typed):
    member = Member(monkeypatch, tmp_path, names=NAMES, on=NAMES, others=["STRANGER-09"])

    async def scene(member):
        _, first = await member.say(ASK)
        await member.say(typed, conversation=first["conversation_id"])

    play(member, scene)
    assert member.commands == [] and member.runs() == []


def test_a_shared_name_is_not_a_button_and_chooses_nothing(monkeypatch, tmp_path):
    names = {DESK: "PC-A · 사무실", LAPTOP: "PC-SAME", THIRD: "PC-SAME"}
    member = Member(monkeypatch, tmp_path, names=names, on=names)

    async def scene(member):
        asked, first = await member.say(ASK)
        assert "a2ui" not in asked and "- PC-A · 사무실" in asked and asked.count("PC-SAME") == 2
        again, _ = await member.say("PC-SAME", conversation=first["conversation_id"])
        assert again.startswith(PROMPTS["ko"]) and member.commands == []
        assert (await member.say("사무실", conversation=first["conversation_id"]))[0] == FOUND

    play(member, scene)
    assert member.commands == [("list", DESK)]


@pytest.mark.parametrize("language, words", [("ko", "PC 이름을 적어 주시면"), ("en", "Type one of these PC names")])
def test_a_screen_without_cards_is_asked_in_words(monkeypatch, tmp_path, language, words):
    member = Member(monkeypatch, tmp_path, names={**NAMES, THIRD: "OLD-03"}, on=NAMES)

    async def scene(member):
        asked, first = await member.say(ASK, cards=False, language=language)
        assert asked.startswith(PROMPTS[language]) and words in asked and "```" not in asked
        assert all("- " + name in asked for name in NAMES.values()) and "OLD-03" in asked
        assert (await member.say("집", conversation=first["conversation_id"], cards=False))[0] == FOUND

    play(member, scene)
    assert member.commands == [("list", LAPTOP)]


def test_choosing_a_pc_gives_no_new_right(monkeypatch, tmp_path):
    read = [{"plan": "files", "action": "tool", "tool_id": "claw.pc.read_file", "arguments": {"path": "D:/a.txt"}},
            {"action": "complete", "answer": "읽었습니다."}]
    write = [{"plan": "files_write", "action": "tool", "tool_id": "claw.pc.write_file",
              "arguments": {"path": "D:/a.txt", "content": "x"}}, {"action": "complete", "answer": "썼습니다."}]
    member = Member(monkeypatch, tmp_path, names=NAMES, on=NAMES, steps=read + write)

    async def scene(member):
        for _ in range(2):
            _, first = await member.say(ASK)
            answer, last = await member.say(NAMES[DESK], conversation=first["conversation_id"])
            assert "권한이 없어요" in answer and last["turn_status"] == "failed"

    play(member, scene)
    assert member.commands == []


def test_a_pc_that_went_off_is_asked_for_again_and_the_first_question_is_kept(monkeypatch, tmp_path):
    names = {**NAMES, THIRD: "THIRD-03"}
    member = Member(monkeypatch, tmp_path, names=names, on=names)

    async def scene(member):
        _, first = await member.say(ASK)
        talk = first["conversation_id"]
        member.presence.on.discard(DESK)
        asked, _ = await member.say(NAMES[DESK], conversation=talk)
        assert sorted(buttons(card_of(asked))) == sorted([NAMES[LAPTOP], "THIRD-03"])
        assert "지금 꺼져 있어요" in " ".join(notes(card_of(asked)))
        assert (await member.say("THIRD-03", conversation=talk))[0] == FOUND

    play(member, scene)
    assert member.commands == [("list", THIRD)]
    assert member.model.heard[-1][-1]["content"] == ASK


def test_the_engine_hears_about_cards_and_its_card_reaches_the_screen_unchanged(monkeypatch, tmp_path):
    card = "표로 보여 드릴게요.\n\n```a2ui\n{\"version\": \"1.0\", \"createSurface\": {\"surfaceId\": \"t\"}}\n```"
    steps = [{"plan": "files_list", "action": "tool", "tool_id": "claw.pc.list_files", "arguments": {"path": "D:"}},
             {"action": "complete", "answer": card}] * 2
    member = Member(monkeypatch, tmp_path, names=NAMES, on=[DESK], steps=steps)

    async def scene(member):
        assert (await member.say(ASK))[0] == card
        assert (await member.say(ASK, cards=False))[0] == card

    play(member, scene)
    told = ['"card": "choice"' in prompt for prompt in member.prompts]
    assert told == [True, True, False, False]
    assert member.answers()[-1] == card
