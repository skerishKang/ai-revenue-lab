"""목록만 보여 달라는 답은 서버가 PC 결과에서 바로 쓴다. 모델은 첫 선택 한 번뿐이고, 나머지는 지금과 같다."""
from __future__ import annotations

import asyncio
import json
import re
from types import SimpleNamespace

import pytest

from _support.pc_choice_rig import DESK, FOUND, LAPTOP, LIST_STEPS, Member, buttons, card_of
from _support.pc_listing import DONE, ENOUGH, FILES, FOLDERS, PLACE, PLAIN, page
from _support.pc_owner_crosscheck import verified_4139_owner  # noqa: F401

pytestmark = pytest.mark.no_model
PC, HOME = "DESK-01 · 사무실", "LAPTOP-02 · 집"
ASK = "내 PC의 D드라이브 목록 보여줘"
FIND = {"path": "자료/봄", "name_contains": "정산", "written_in_this_message": True}
FIND_ASK = "자료/봄 안에서 이름에 “정산”이 든 파일 찾아"


def found(names, **more):
    rows = [{"path": name, "size_bytes": 1, "modified_utc": "2026-12-01T00:00:00Z", "content_state": "name_only",
             "line": None, "snippet": "", "reason": ""} for name in names]
    return json.dumps({"ok": True, "query": "정산", "mode": "name", "engine": "list", "office": "none", "count": len(rows),
                       "status": "completed", "truncation_reason": "none", "continuation_allowed": False, "next_cursor": None,
                       "has_more": False, "truncated": False, "scan_truncated": False, "entries": rows, **more}, ensure_ascii=False)


def names_in(answer):
    return [row[1:-1] for row in re.findall(r"^- (.*)$", answer, re.M)]


def turns(monkeypatch, tmp_path, *asks, names=None, steps=None, **more):
    """질문들을 한 대화에서 차례로 한다. (회원, [(답, 마지막 신호)])"""
    names = names or {DESK: PC}
    member = Member(monkeypatch, tmp_path, names=names, on=names, steps=steps if steps is not None else [DONE] * 4,
                    folders=[("자료", "C:/모음/자료")])
    member.results = {"list": page()}
    for name, value in more.items():
        setattr(member, name, value)

    async def go():
        said, conversation = [], None
        async with member.running():
            for text, choice, language in asks:
                member.model.choice = choice
                said.append(await member.say(text, conversation=conversation, language=language))
                conversation = said[-1][1].get("conversation_id")
        return said

    return member, asyncio.run(asyncio.wait_for(go(), timeout=120))


def calls(member):
    return member.model.calls + len(member.prompts)


@pytest.mark.parametrize("choice, text, kind, results, names", [
    (("files_list", PLAIN), ASK, "list", {}, FOLDERS + FILES),
    (("query_drives", {"only_which_drives": True, **ENOUGH}), "D 드라이브가 있는지 드라이브 목록으로 확인해.", "drives", {}, ["C:", "D:"]),
    (("files_list", {**FIND, **ENOUGH}), FIND_ASK, "list", {"list": found(["정산/a.xlsx", "정산 [x](y).txt"])},
     ["정산/a.xlsx", "정산 [x](y).txt"]),
], ids=["list", "drives", "find-by-name"])
def test_a_plain_listing_takes_one_model_call(monkeypatch, tmp_path, choice, text, kind, results, names):
    for name in ("now", "before"):
        (tmp_path / name).mkdir()
    more = {"results": {"list": page(), **results}}
    now, [(answer, last)] = turns(monkeypatch, tmp_path / "now", (text, choice, "ko"), **more)
    marked = {key: value for key, value in choice[1].items() if key not in ENOUGH}
    before, [(told, ended)] = turns(monkeypatch, tmp_path / "before", (text, (choice[0], marked), "ko"), **more)
    print("MODEL_CALLS %s before=%d after=%d" % (kind, calls(before), calls(now)))
    assert (calls(before), calls(now), now.prompts, told) == (2, 1, [], FOUND)
    assert names_in(answer) == names and PC in answer.splitlines()[0]
    assert last["turn_status"] == ended["turn_status"] == "complete"
    assert now.commands == before.commands == [(kind, DESK)] and now.runs() == before.runs()
    assert now.answers()[-1] == answer, "the saved conversation holds exactly what was shown"
    assert "source=server" in now.engine_log and "source=server" not in before.engine_log
    for name in ("사진", "정산", "사무실"):
        assert name not in now.engine_log


def test_first_of_623(monkeypatch, tmp_path):
    """운영의 모양 그대로다: 623개 가운데 앞의 50개, 종료 번호 없음."""
    files = [f"{number:03}.txt" for number in range(47)]
    member, [(answer, last)] = turns(monkeypatch, tmp_path, (ASK, ("files_list", PLAIN), "ko"),
                                     results={"list": page(files=files, total=623, has_more=True)})
    row = member.db.execute("SELECT termination, exit_code, state FROM oracle_mesh_dispatch").fetchone()
    assert tuple(row) == ("no_exit_code", None, "done")
    assert member.prompts == [] and "source=server" in member.engine_log and "listing=result" not in member.engine_log
    assert names_in(answer) == FOLDERS + files and "모두 623개 가운데 1~50번째" in answer
    assert "더 있어요" in answer.splitlines()[-1] and last["turn_status"] == "complete"


@pytest.mark.parametrize("choice, text, given, note", [
    ("files_list", ASK, {"results": {"list": json.dumps(json.loads(page())["items"])}}, "termination=no_exit_code"),
    ("files_list", ASK, {"results": {"list": "null"}}, "termination=no_exit_code"),
    ("files_list", ASK, {"termination": "output_too_large", "exit_code": 0}, "termination=output_too_large"),
    ("files_list", ASK, {"exit_code": 0, "termination": "no_exit_code"}, "exit_code=0"),
    ("files_list", FIND_ASK, {"results": {"list": found(["정산.txt"], status=None)}}, "termination=no_exit_code"),
    ("query_drives", "D 드라이브가 있는지 드라이브 목록으로 확인해.", {"results": {"drives": '[{"Name":"C"}]'}}, "termination=no_exit_code"),
], ids=["not-counted-by-the-pc", "nothing-said", "cut", "code-with-an-odd-ending", "search-not-said-done", "drives-in-another-shape"])
def test_an_ending_that_proves_nothing_is_left_to_the_model(monkeypatch, tmp_path, choice, text, given, note):
    wish = {"only_which_drives": True, **ENOUGH} if choice == "query_drives" else (
        {**FIND, **ENOUGH} if text == FIND_ASK else PLAIN)
    member, [(answer, _)] = turns(monkeypatch, tmp_path, (text, (choice, wish), "ko"), **given)
    assert answer == FOUND and len(member.prompts) == 1 and "source=server" not in member.engine_log
    assert note in next(line for line in member.engine_log.splitlines() if "listing=result" in line)


@pytest.mark.parametrize("termination, code", [
    ("output_too_large", None), ("timed_out", None), ("cancelled", None), ("not_executed", None), ("exited", 1)])
def test_a_command_that_did_not_end_well_is_never_a_list(monkeypatch, tmp_path, termination, code):
    member, [(answer, _)] = turns(monkeypatch, tmp_path, (ASK, ("files_list", PLAIN), "ko"),
                                  exit_code=code, termination=termination)
    assert names_in(answer) == [] and "source=server" not in member.engine_log


@pytest.mark.parametrize("code", [None, 0], ids=["over-the-mesh", "by-the-helper"])
def test_either_way_the_result_came_the_answer_is_the_same(monkeypatch, tmp_path, code):
    member, [(answer, _)] = turns(monkeypatch, tmp_path, (ASK, ("files_list", PLAIN), "ko"), exit_code=code)
    assert names_in(answer) == FOLDERS + FILES and member.prompts == []


def test_one_question_is_counted_once(monkeypatch, tmp_path):
    asked = []

    class Gate:
        async def authorize(self, **named):
            asked.append(named)
            return SimpleNamespace(allowed=True)

    member = Member(monkeypatch, tmp_path, names={DESK: PC}, on=[DESK], steps=[DONE])
    member.app.state.usage_gate_enforced, member.app.state.usage_gate = True, Gate()
    counts = []

    async def go():
        async with member.running():
            for choice in (PLAIN, PLACE):
                member.model.choice = ("files_list", choice)
                await member.say(ASK)
                counts.append(len(asked))
                asked.clear()

    asyncio.run(asyncio.wait_for(go(), timeout=120))
    assert counts == [1, 1] and len(member.prompts) == 1


@pytest.mark.parametrize("given", [
    {}, {"needs_more_than_names": False}, {"asks_for_several_things": False}, {**ENOUGH, "needs_more_than_names": True},
    {**ENOUGH, "asks_for_several_things": True}, {**ENOUGH, "asks_for_several_things": "false"},
], ids=["neither", "only-the-first", "only-the-second", "more-than-names", "several-things", "a-word"])
@pytest.mark.parametrize("tool, place, text", [
    ("files_list", PLACE, ASK), ("files_list", FIND, FIND_ASK),
    ("query_drives", {"only_which_drives": True}, "D 드라이브가 있는지 드라이브 목록으로 확인해."),
], ids=["list", "find-by-name", "drives"])
def test_unless_both_say_no(monkeypatch, tmp_path, tool, place, text, given):
    """빠진 칸이 있어도 도구 부르기는 그대로 되고, 답은 전처럼 모델이 쓴다."""
    member, [(answer, last)] = turns(monkeypatch, tmp_path, (text, (tool, {**place, **given}), "ko"),
                                     results={"list": found(["정산.txt"]) if place is FIND else page()})
    assert answer == FOUND and last["turn_status"] == "complete" and len(member.commands) == 1
    assert len(member.prompts) == 1 and "listing=not_marked" in member.engine_log and "source=server" not in member.engine_log


@pytest.mark.parametrize("given, text", [
    ({"path": "D:", **ENOUGH}, ASK), ({**PLAIN, "path": "D:/견적"}, "내 PC의 그 폴더 목록 보여줘"),
], ids=["not-sure", "that-folder"])
def test_the_mark_alone_does_nothing_when_the_engine_chooses(monkeypatch, tmp_path, given, text):
    member, [(answer, _)] = turns(monkeypatch, tmp_path, (text, ("files_list", given), "ko"), steps=[LIST_STEPS[0], DONE])
    assert answer == FOUND and len(member.prompts) == 2 and "source=server" not in member.engine_log


@pytest.mark.parametrize("more", [
    {"exit_code": 1}, {"results": {"list": '{"error":"path_not_found"}'}}, {"results": {"list": "부서진 글"}},
    {"results": {"list": page(truncated=True)}}, {"results": {"list": page(skipped_folders=2)}},
    {"results": {"list": page(files=["a\u2028b.txt"])}},
], ids=["failed", "no-such-folder", "broken", "cut", "folders-left-out", "unshowable-name"])
def test_what_is_not_a_whole_success_is_told_as_before(monkeypatch, tmp_path, more):
    said = []
    for name, given in (("now", PLAIN), ("before", PLACE)):
        (tmp_path / name).mkdir()
        member, [(answer, last)] = turns(monkeypatch, tmp_path / name, (ASK, ("files_list", given), "ko"), **more)
        said.append((answer, last.get("turn_status"), len(member.prompts), member.commands, member.runs()))
        assert "source=server" not in member.engine_log
    assert said[0] == said[1] and not names_in(said[0][0])


@pytest.mark.parametrize("cut", [{"truncated": True}, {"scan_truncated": True}], ids=lambda cut: next(iter(cut)))
def test_a_part_of_a_search_is_told_by_the_model(monkeypatch, tmp_path, cut):
    member, [(answer, _)] = turns(monkeypatch, tmp_path, (FIND_ASK, ("files_list", {**FIND, **ENOUGH}), "ko"),
                                  results={"list": found(["정산.txt"], **cut)})
    assert answer == FOUND and len(member.prompts) == 1


def test_an_empty_folder_and_the_members_language(monkeypatch, tmp_path):
    empty = {"list": page([], [])}
    for language, words in (("ko", "비어 있어요"), ("en", "This folder is empty")):
        (tmp_path / language).mkdir()
        member, [(answer, _)] = turns(monkeypatch, tmp_path / language, (ASK, ("files_list", PLAIN), language), results=empty)
        assert words in answer and member.prompts == [] and names_in(answer) == []


def test_next_in_order(monkeypatch, tmp_path):
    """이어서 보기와 "두 번째 폴더"는 다음 차례의 모델이 저장된 답을 보고 고른다."""
    files = [f"{number:02}.txt" for number in range(47)]
    steps = [{**LIST_STEPS[0], "arguments": {"path": "D:", "offset": 50}}, DONE,
             {**LIST_STEPS[0], "arguments": {"path": "D:/" + "사진"}}, DONE]
    first = page(files=files, total=120, has_more=True)
    member, said = turns(monkeypatch, tmp_path, (ASK, ("files_list", PLAIN), "ko"),
                         ("이어서 보여 줘", ("files_list", {}), "ko"), ("두 번째 폴더 열어 줘", ("files_list", {}), "ko"),
                         steps=steps, results={"list": first})
    answer = said[0][0]
    assert "모두 120개 가운데 1~50번째" in answer and "“이어서 보여 줘”" in answer.splitlines()[-1]
    assert names_in(answer) == FOLDERS + files
    assert [one[0] for one in said[1:]] == [FOUND, FOUND] and len(member.prompts) == 4 and len(member.commands) == 3
    for prompt in (member.prompts[0], member.prompts[2]):
        places = [prompt.find(name) for name in FOLDERS + files]
        assert -1 not in places and places == sorted(places)


def test_a_pc_chosen_on_the_card_still_takes_one_model_call(monkeypatch, tmp_path):
    names = {DESK: PC, LAPTOP: HOME}
    member = Member(monkeypatch, tmp_path, names=names, on=names, steps=[DONE])
    member.model.choice, member.results = ("files_list", PLAIN), {"list": page()}

    async def go():
        async with member.running():
            asked, last = await member.say(ASK)
            assert HOME in buttons(card_of(asked))
            return await member.say(HOME, conversation=last["conversation_id"])

    answer, _ = asyncio.run(asyncio.wait_for(go(), timeout=120))
    assert HOME in answer.splitlines()[0] and names_in(answer) == FOLDERS + FILES
    assert member.prompts == [] and member.commands == [("list", LAPTOP)]


def test_a_browser_cannot_ask_for_it(monkeypatch, tmp_path):
    member = Member(monkeypatch, tmp_path, names={DESK: PC}, on=[DESK], steps=[DONE])
    member.model.choice, member.results = ("files_list", PLACE), {"list": page()}

    async def go():
        async with member.running():
            return await member.say(ASK, **ENOUGH, tool_arguments=PLAIN,
                                    pc_first_decision={"plain": {"pc": "x", "language": "ko"}})

    asyncio.run(asyncio.wait_for(go(), timeout=120))
    assert "source=server" not in member.engine_log
