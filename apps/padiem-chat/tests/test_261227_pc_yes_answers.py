"""파일을 바꾸기 전에 서버가 물은 질문에 "네"라고 답하면, 그 일을 그 PC에서 한 번만 한다.

채팅 길, 엔진 프로세스, 저장소, PC로 보내는 명령이 실제 것이다.
"""
from __future__ import annotations

import asyncio

import pytest

from _support.pc_change_rig import BEFORE, CHANGES, Changing, DESK, DONE, FILE, LAPTOP, OTHER, step
from _support.pc_owner_crosscheck import verified_4139_owner  # noqa: F401
from app.pc_yes_answer import change_tool, without_consent

pytestmark = pytest.mark.no_model
EVERY = pytest.mark.parametrize("change", list(CHANGES))
RISKY = pytest.mark.parametrize("change", ["write", "delete"])
UNTOUCHED = {"메모.txt": BEFORE}


def play(monkeypatch, tmp_path, change, scene, *, steps=None):
    """회원이 부탁하고 서버가 물은 다음 ``scene(pc, 대화)``을 한다."""
    pc = Changing(monkeypatch, tmp_path, change, steps or [step(change), step(change), *[DONE] * 4])

    async def go():
        async with pc.running():
            asked, last = await pc.ask(CHANGES[change][2])
            assert last["turn_status"] == "needs_confirmation" and asked.endswith(CHANGES[change][3])
            assert (pc.folder(), pc.saved) == (UNTOUCHED, []), "묻기만 하고 아무것도 하지 않는다"
            return await scene(pc, last["conversation_id"])

    return pc, asyncio.run(asyncio.wait_for(go(), 120))


@EVERY
def test_yes_does_what_was_asked_once(monkeypatch, tmp_path, change):
    async def yes_twice(pc, chat):
        said, last = await pc.ask("네", chat)
        done = pc.folder(), len(pc.saved)
        await pc.ask("네", chat)
        return said, last, done

    pc, (said, last, done) = play(monkeypatch, tmp_path, change, yes_twice)
    assert "error" not in last and (last["turn_status"], said.splitlines()[0]) == ("complete", "했습니다.")
    assert done == (CHANGES[change][4], 1)
    assert (pc.folder(), len(pc.saved), pc.went_to()) == (CHANGES[change][4], 1, [DESK]), "두 번째 네는 아무 일도 하지 않는다"


@RISKY
def test_two_yeses_at_the_same_moment_run_once(monkeypatch, tmp_path, change):
    async def together(pc, chat):
        return await asyncio.gather(pc.ask("네", chat), pc.ask("네", chat))

    pc, replies = play(monkeypatch, tmp_path, change, together)
    assert (pc.folder(), len(pc.saved)) == (CHANGES[change][4], 1)
    assert sorted(last.get("turn_status") for _said, last in replies) == ["complete", "needs_confirmation"]


@EVERY
def test_no_does_nothing(monkeypatch, tmp_path, change):
    pc, _reply = play(monkeypatch, tmp_path, change, lambda pc, chat: pc.ask("아니요", chat))
    assert (pc.folder(), pc.saved) == (UNTOUCHED, [])


@RISKY
def test_other_words_in_between_take_the_question_back(monkeypatch, tmp_path, change):
    async def changed_mind(pc, chat):
        pc.talks = True
        await pc.ask("아니다, 커피 이야기나 하자", chat)
        pc.talks = False
        return await pc.ask("네", chat)

    pc, _reply = play(monkeypatch, tmp_path, change, changed_mind)
    assert (pc.folder(), pc.saved) == (UNTOUCHED, [])


@RISKY
@pytest.mark.parametrize("exact", [True, False], ids=["word-for-word", "own-words"])
def test_a_question_the_model_made_up_is_asked_again_by_the_server(monkeypatch, tmp_path, change, exact):
    verb = CHANGES[change][3]
    made_up = (f"이 폴더는 사전 위임 밖입니다 — 승인하거나 설정에서 위임을 추가하세요 `{FILE}` 파일을 {verb}"
               if exact else f"`{FILE}` 파일을 {verb}")

    async def model_asks(pc, chat):
        pc.text, pc.talks = made_up, True
        shown, _last = await pc.ask("고마워. 다음은?", chat)
        assert shown == made_up
        pc.talks = False
        again, last = await pc.ask("네", chat)
        before = pc.folder(), len(pc.saved)
        await pc.ask("네", chat)
        return again, last, before

    pc, (again, last, before) = play(
        monkeypatch, tmp_path, change, model_asks, steps=[*[step(change)] * 3, *[DONE] * 3])
    assert last["turn_status"] == "needs_confirmation" and again.endswith(verb) and before == (UNTOUCHED, 0)
    assert (pc.folder(), len(pc.saved)) == (CHANGES[change][4], 1), "서버의 질문에 답한 네는 실행된다"


@pytest.mark.parametrize("change, other", [
    ("delete", step("delete", path=OTHER)), ("write", step("write", path=OTHER)), ("write", step("delete"))],
    ids=["delete-another-file", "write-another-file", "another-work"])
def test_yes_never_covers_another_file_or_another_work(monkeypatch, tmp_path, change, other):
    pc, (said, last) = play(
        monkeypatch, tmp_path, change, lambda pc, chat: pc.ask("네", chat), steps=[step(change), other, DONE])
    assert last["turn_status"] == "needs_confirmation" and "까요?" in said
    assert (pc.folder(), pc.saved) == (UNTOUCHED, [])


@RISKY
def test_yes_stays_on_the_pc_the_question_was_about(monkeypatch, tmp_path, change):
    pc, (_said, last) = play(
        monkeypatch, tmp_path, change, lambda pc, chat: pc.ask("네", chat, device_id=LAPTOP))
    assert last["turn_status"] == "complete" and pc.went_to() == [DESK]


def test_a_question_without_its_pc_is_asked_again(monkeypatch, tmp_path):
    """이 기록을 남기기 전에 물은 질문. 어느 PC였는지 모르므로 다시 묻는다."""
    async def older(pc, chat):
        pc.db.execute("UPDATE claw_run_history SET result_summary=NULL")
        said, last = await pc.ask("네", chat)
        before = len(pc.saved)
        await pc.ask("네", chat)
        return said, last, before

    pc, (said, last, before) = play(
        monkeypatch, tmp_path, "delete", older, steps=[*[step("delete")] * 3, DONE])
    assert (last["turn_status"], before, len(pc.saved)) == ("needs_confirmation", 0, 1) and said.endswith("지울까요?")


def test_the_run_list_does_not_show_what_the_server_keeps(monkeypatch, tmp_path):
    async def listed(pc, _chat):
        from _support.engine_over_loopback import OWNER
        kept = pc.db.execute("SELECT result_summary FROM claw_run_history").fetchone()["result_summary"]
        return kept, await pc.store.list_recent_claw_runs(OWNER)

    _pc, (kept, runs) = play(monkeypatch, tmp_path, "delete", listed)
    assert kept.endswith(DESK) and [run["result_summary"] for run in runs] == [None]


def test_only_the_servers_change_questions_open_a_change_tool():
    assert change_tool("`a.txt` 파일을 이렇게 바꿀까요?") == "files_edit"
    assert {change_tool(f"`a` {verb}까요?") for verb in ("저장할", "옮길", "지울", "만들")} == {"files_write"}
    assert [change_tool(text) for text in ("이 명령을 실행할까요?", "목록을 확인할까요?", "", None)] == [None] * 4


def test_the_mark_leaves_the_rest_of_the_context_as_it_was():
    said = [{"role": "user", "content": "지워줘"}, {"role": "assistant", "content": "지울까요?"},
            {"role": "user", "content": "네"}, {"role": "tool_result", "content": "자료", "source": "web"}]
    marked = without_consent(said)
    assert marked[0] == said[0] and marked[2:] == said[2:]
    assert marked[1]["content"].endswith("지울까요?") and marked[1] != said[1]
    assert without_consent(said[2:]) == said[2:] and without_consent(None) is None
