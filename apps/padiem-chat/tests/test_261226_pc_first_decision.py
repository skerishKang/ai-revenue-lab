"""첫 모델이 고른 읽기를 엔진이 그대로 써서 모델을 한 번 덜 부른다. 분명하지 않으면 지금까지처럼 엔진이 고른다."""
from __future__ import annotations

import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from _support.engine_over_loopback import link
from _support.pc_choice_rig import DESK, FOUND, LAPTOP, Member, LIST_STEPS, buttons, card_of
from _support.pc_owner_crosscheck import verified_4139_owner  # noqa: F401
from app import pc_first_decision as first

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from tools import pc_step_cases as cases  # noqa: E402

pytestmark = pytest.mark.no_model
ASK = "내 PC의 D드라이브 목록 보여줘"
NAMES = {DESK: "DESK-01 · 사무실", LAPTOP: "LAPTOP-02 · 집"}
DONE = {"action": "complete", "answer": FOUND}
HERE = {"written_in_this_message": True}
ONE = [{"label": "작업", "path": "C:/Users/me/작업"}]
TWO = [{"label": "D:", "path": "D:"}, {"label": "문서", "path": "C:/Users/me/문서"}]


# -- 자리를 믿어도 되는가 ------------------------------------------------------------------------

def chosen(case, **more):
    """첫 모델이 답을 알고 있을 때 적을 칸."""
    if case.expected == cases.DRIVE:
        return "query_drives", {"only_which_drives": True}
    given = {"path": case.args.get("path", ""), **HERE, **more}
    if case.expected == cases.NAME:
        return "files_list", {**given, "name_contains": case.args["query"]}
    return ("files" if case.expected == cases.READ else "files_list"), given


@pytest.mark.parametrize("case", [case for case in cases.CASES if case.expected in (
    cases.DRIVE, cases.LIST, cases.NAME, cases.READ)], ids=lambda case: case.question)
def test_a_step_is_taken_only_with_the_right_place(case):
    """모델이 앞 대화에서 짐작한 자리까지 "이번 글에 있다"고 잘못 적어도 틀린 자리는 쓰지 않는다."""
    tool, given = chosen(case)
    decision, reason = first.first_decision(tool, given, text=case.question, roots=ONE)
    if case.kind == "reference" or case.args.get("path", "") in ("", ".") and case.expected != cases.DRIVE:
        assert decision is None and reason in (first.NOT_IN_MESSAGE, first.NO_PLACE)
    else:
        assert decision == {"tool_id": case.expected, "arguments": dict(case.args)} and reason == first.SENT


@pytest.mark.parametrize("case", [case for case in cases.CASES if case.expected not in (
    cases.DRIVE, cases.LIST, cases.NAME, cases.READ)], ids=lambda case: case.question)
def test_a_question_that_is_not_plain_looking_never_opens_what_it_did_not_name(case):
    for tool in ("files_list", "files"):
        given = {"path": str(case.args.get("path") or "비밀/다른 곳.txt"), **HERE}
        decision, _reason = first.first_decision(tool, given, text=case.question, roots=ONE)
        assert decision is None or all(part in case.question for part in decision["arguments"]["path"].split("/"))
        assert decision is None or decision["tool_id"] in (cases.LIST, cases.READ)
    for tool in ("files_write", "browser", "files_edit", "shell", None):
        assert first.first_decision(tool, {"path": "작업/a.txt", **HERE}, text=case.question, roots=ONE) == (
            None, first.NOT_A_READ)


@pytest.mark.parametrize("given, text, roots, reason", [
    ({}, "목록 보여줘", TWO, first.NO_PLACE), ({"path": ".", **HERE}, "목록 보여줘", ONE, first.NO_PLACE),
    ({"path": "D:"}, ASK, TWO, first.UNCLEAR), ({"path": "D:", "written_in_this_message": "true"}, ASK, TWO, first.UNCLEAR),
    ({"path": "D:", **HERE}, "그 드라이브 목록 보여줘", TWO, first.NOT_IN_MESSAGE),
    ({"path": "D:/견적", **HERE}, "거기 견적 폴더 보여줘", TWO, first.NOT_IN_MESSAGE),
    ({"path": "E:", **HERE}, "E드라이브 목록 보여줘", TWO, first.NOT_OPEN),
    ({"path": "C:/Windows", **HERE}, "C:/Windows 보여줘", TWO, first.NOT_OPEN),
    ({"path": "D:/../C", **HERE}, "D:/../C 보여줘", TWO, first.NOT_OPEN),
    ({"path": "견적", **HERE}, "견적 폴더 보여줘", TWO, first.NOT_OPEN),
    ({"path": "작업", **HERE}, "작업 폴더 보여줘", ONE, first.TWO_PLACES),
    ({"path": "자료/a", **HERE}, "자료/a 보여줘", [{"label": "자료", "path": "D:/1"}, {"label": "자료", "path": "D:/2"}],
     first.NOT_OPEN),
    ({"path": "D:", "name_contains": "정산", **HERE}, ASK, TWO, first.NOT_IN_MESSAGE),
    ({"path": ["D:"], **HERE}, ASK, TWO, first.NO_PLACE), ("D:", ASK, TWO, first.NO_PLACE),
    ({"path": "D:", **HERE}, ASK, [], first.NOT_OPEN),
])
def test_anything_unclear_is_left_to_the_engine(given, text, roots, reason):
    assert first.first_decision("files_list", given, text=text, roots=roots) == (None, reason)


def test_labels_are_told_without_a_real_path():
    note = first.places_note(TWO)
    assert "D:, 문서" in note and "Users" not in note
    assert first.open_places([{**link(DESK), "roots": TWO}, {**link(LAPTOP), "roots": ONE}], LAPTOP) == ONE
    assert first.open_places([{**link(DESK), "roots": TWO}], LAPTOP) == [] and first.places_note([]) == ""


# -- 채팅 길에서 엔진까지 -------------------------------------------------------------------------

def play(member, scene):
    async def go():
        async with member.running():
            return await scene(member)

    return asyncio.run(asyncio.wait_for(go(), timeout=120))


def asked_once(monkeypatch, tmp_path, *, tool, given, text, steps, names=None):
    names = names or {DESK: NAMES[DESK]}
    member = Member(monkeypatch, tmp_path, names=names, on=names, steps=steps,
                    folders=[("자료", "C:/모음/자료")])
    member.model.choice, decide = (tool, given), first.first_decision
    member.reasons = []

    def noted(*args, **named):
        found = decide(*args, **named)
        member.reasons.append(found[1])
        return found

    monkeypatch.setattr(first, "first_decision", noted)

    async def scene(member):
        return await member.say(text)

    return member, play(member, scene)


READ = {"plan": "files", "action": "tool", "tool_id": "claw.pc.read_file", "arguments": {"path": "D:/메모.txt"}}
DRIVES = {"plan": "query_drives", "action": "tool", "tool_id": "claw.pc.query_drives", "arguments": {}}
FIND = {"plan": "files_list", "action": "tool", "tool_id": "claw.pc.search_files", "arguments": {"path": "자료/봄", "query": "정산"}}


@pytest.mark.parametrize("tool, given, text, own, kind", [
    ("files_list", {"path": "D:", **HERE}, ASK, LIST_STEPS[0], "list"),
    ("query_drives", {"only_which_drives": True}, "D 드라이브가 있는지 드라이브 목록으로 확인해.", DRIVES, "drives"),
    ("files", {"path": "D:/메모.txt", **HERE}, "내 PC의 D:/메모.txt 읽어 줘", READ, "read"),
    ("files_list", {"path": "자료/봄", "name_contains": "정산", **HERE}, "자료/봄 안에서 이름에 “정산”이 든 파일 찾아", FIND, "list"),
], ids=["list", "drives", "read", "find-by-name"])
def test_a_clear_first_choice_saves_one_model_call_and_changes_nothing_else(
        monkeypatch, tmp_path, tool, given, text, own, kind):
    (tmp_path / "now").mkdir(), (tmp_path / "before").mkdir()
    now, said = asked_once(monkeypatch, tmp_path / "now", tool=tool, given=given, text=text, steps=[DONE])
    before, said_before = asked_once(monkeypatch, tmp_path / "before", tool=tool, given={}, text=text, steps=[own, DONE])
    print("MODEL_CALLS %s before=%d after=%d" % (
        kind, before.model.calls + len(before.prompts), now.model.calls + len(now.prompts)))
    assert (len(before.prompts), len(now.prompts)) == (2, 1)
    assert said[0] == said_before[0] == FOUND and said[1]["turn_status"] == said_before[1]["turn_status"] == "complete"
    assert now.commands == before.commands == [(kind, DESK)]
    assert now.runs() == before.runs()
    assert [{**scope, "source": ""} for scope in now.scopes()] == [{**scope, "source": ""} for scope in before.scopes()]
    assert "first=used" in now.engine_log and "first=" not in before.engine_log
    assert now.model.context[0].count("[열린 곳]") == 1 and "D:, 자료" in now.model.context[0]
    assert "모음" not in now.model.context[0]


@pytest.mark.parametrize("given, text", [
    ({}, ASK), ({"path": "D:"}, ASK), ({"path": "D:/견적", **HERE}, "내 PC의 그 폴더 목록 보여줘"),
    ({"path": "C:/Windows", **HERE}, "내 PC의 C:/Windows 폴더 보여줘"),
], ids=["empty", "not-sure", "that-folder", "not-open"])
def test_an_unclear_first_choice_costs_nothing_and_the_engine_chooses(monkeypatch, tmp_path, given, text):
    member, (answer, last) = asked_once(
        monkeypatch, tmp_path, tool="files_list", given=given, text=text, steps=[LIST_STEPS[0], DONE])
    assert (answer, last["turn_status"], len(member.prompts)) == (FOUND, "complete", 2)
    assert member.commands == [("list", DESK)]


def test_a_step_the_engine_would_refuse_is_dropped_and_the_model_chooses(monkeypatch, tmp_path):
    """Chat이 잘못 넘겨도 엔진은 자기 규칙으로 보고, 거절된 말을 모델에게 보이지 않은 채 다시 고르게 한다."""
    monkeypatch.setattr(first, "first_decision", lambda *_args, **_named: (
        {"tool_id": "claw.pc.read_file", "arguments": {"path": "D:/메모.txt"}}, first.SENT))
    member, (answer, last) = asked_once(
        monkeypatch, tmp_path, tool="files_list", given={}, text=ASK, steps=[LIST_STEPS[0], DONE])
    assert (answer, last["turn_status"], member.commands) == (FOUND, "complete", [("list", DESK)])
    assert "first=refused" in member.engine_log and "pc_scope_denied" not in member.prompts[0].split("Verified tool")[-1]


@pytest.mark.parametrize("decision", [
    {"tool_id": "claw.pc.delete_file", "arguments": {"path": "D:/a.txt"}},
    {"tool_id": "claw.pc.write_file", "arguments": {"path": "D:/a.txt", "content": "x"}},
    {"tool_id": "claw.pc.browser_open", "arguments": {"url": "https://example.com/"}},
    {"tool_id": "claw.pc.list_files", "arguments": {"path": "D:", "device_id": "node//x"}},
    {"tool_id": "claw.pc.list_files", "arguments": {"path": ""}},
])
def test_anything_but_looking_never_leaves_chat(monkeypatch, tmp_path, decision):
    monkeypatch.setattr(first, "first_decision", lambda *_args, **_named: (decision, first.SENT))
    member, _ = asked_once(monkeypatch, tmp_path, tool="files_list", given={}, text=ASK, steps=[DONE])
    assert member.commands == [] and member.prompts == []


def test_a_browser_cannot_send_a_decision(monkeypatch, tmp_path):
    member = Member(monkeypatch, tmp_path, names={DESK: NAMES[DESK]}, on=[DESK], steps=[LIST_STEPS[0], DONE])

    async def scene(member):
        return await member.say(ASK, pc_first_decision={"tool_id": "claw.pc.list_files", "arguments": {"path": "D:"}},
                                tool_arguments={"path": "D:", **HERE})

    answer, _last = play(member, scene)
    assert "first=" not in member.engine_log and (answer == FOUND) == (len(member.prompts) == 2)


def test_a_pc_chosen_on_the_card_continues_with_the_same_first_choice(monkeypatch, tmp_path):
    member = Member(monkeypatch, tmp_path, names=NAMES, on=NAMES, steps=[DONE])
    member.model.choice = ("files_list", {"path": "D:", **HERE})

    async def scene(member):
        asked, last = await member.say(ASK)
        assert NAMES[LAPTOP] in buttons(card_of(asked))
        return await member.say(NAMES[LAPTOP], conversation=last["conversation_id"])

    assert play(member, scene)[0] == FOUND
    assert member.commands == [("list", LAPTOP)] and len(member.prompts) == 1


def test_a_first_step_that_finds_nothing_is_not_sent_again(monkeypatch, tmp_path):
    """첫 단계가 PC에 한 번 갔으면, 그 뒤는 엔진이 결과를 보고 잇는다."""
    member, (answer, _last) = asked_once(
        monkeypatch, tmp_path, tool="files_list", given={"path": "D:", **HERE}, text=ASK,
        steps=[{**DRIVES}, DONE])
    assert answer == FOUND and member.commands == [("list", DESK), ("drives", DESK)]


#: 첫 모델이 두 칸에 적을 수 있는 것. 빠진 것도 있고, 참/거짓이 아닌 것도 있다.
MARKS = [None, True, False, "false", 0, "", []]
STEPS = {"list": ("files_list", {"path": "D:", **HERE}, ASK), "drives": ("query_drives", {"only_which_drives": True}, ASK),
         "find": ("files_list", {"path": "D:", **HERE, "name_contains": "정산"}, "D드라이브에서 정산이 든 파일 찾아 줘"),
         "read": ("files", {"path": "D:/메모.txt", **HERE}, "D:/메모.txt 읽어 줘")}


@pytest.mark.parametrize("step", STEPS)
@pytest.mark.parametrize("names", MARKS, ids=repr)
@pytest.mark.parametrize("things", MARKS, ids=repr)
def test_only_two_plain_noes_let_the_server_show_the_names(step, names, things):
    tool, given, text = STEPS[step]
    marks = {key: value for key, value in zip(first.PLAIN_QUESTIONS, (names, things), strict=True) if value is not None}
    links = [{**link(DESK), "label": NAMES[DESK]}]
    told = first.decide(SimpleNamespace(state=SimpleNamespace(), headers={}), tool, {**given, **marks},
                        text=text, links=links, device_id=DESK)
    bare = first.first_decision(tool, given, text=text, roots=first.open_places(links, DESK))[0]
    plain = {"plain": {"pc": NAMES[DESK], "language": "ko"}} if names is False and things is False and step != "read" else {}
    assert bare is not None and told == {**bare, **plain}, "the two answers never travel with the step"


def test_both_questions_are_asked_of_the_two_tools_that_only_show_names():
    from app.chat_pc_drive import CHAT_PC_TOOL_DEFINITIONS

    asked = {tool.name: tool.to_provider_schema()["function"]["parameters"] for tool in CHAT_PC_TOOL_DEFINITIONS}
    for name in ("query_drives", "files_list"):
        assert asked[name]["required"] == list(first.PLAIN_QUESTIONS)
        assert {key: asked[name]["properties"][key] for key in first.PLAIN_QUESTIONS} == first.PLAIN_QUESTIONS
    for name in ("files", "browser"):
        assert "required" not in asked[name] and not set(first.PLAIN_QUESTIONS) & set(asked[name]["properties"])


def test_the_engine_never_sees_the_two_answers(monkeypatch, tmp_path):
    import httpx

    sent, send = [], httpx.AsyncClient.send

    async def seen(self, request, **named):
        sent.append(request.read().decode())
        return await send(self, request, **named)

    monkeypatch.setattr(httpx.AsyncClient, "send", seen)
    given = {"path": "D:", **HERE, **dict.fromkeys(first.PLAIN_QUESTIONS, False)}
    member, _ = asked_once(monkeypatch, tmp_path, tool="files_list", given=given, text=ASK, steps=[DONE])
    assert member.prompts == [] and any("claw.pc.list_files" in body for body in sent)
    assert not any(name in body for name in first.PLAIN_QUESTIONS for body in sent)


def test_the_reason_is_kept_in_the_turns_own_line_without_the_place(monkeypatch, tmp_path):
    from app import request_telemetry

    kept = []
    monkeypatch.setattr(request_telemetry, "emit_turn_summary", lambda **named: kept.append(named["metrics"]))
    asked_once(monkeypatch, tmp_path, tool="files_list", given={"path": "D:", **HERE}, text=ASK, steps=[DONE])
    assert [row["pc_first_decision"] for row in kept] == [first.SENT]
    assert "pc_first_decision" in request_telemetry._TURN_TEXT_METRICS and "D:" not in str(kept)
