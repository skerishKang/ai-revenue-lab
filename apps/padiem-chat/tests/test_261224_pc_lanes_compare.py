"""같은 PC 일을 작업 길과 채팅 길에 시키고 남는 결과를 견준다.

``test_261224_answer_lanes_compare.py``와 같은 규칙이다. ``RIGHT``는 길이 하나로 합쳐졌을 때의
결과이고, ``STILL_DIFFERENT``는 맞아서가 아니라 아직 고치지 않아서 다른 곳이다.

- 목록에 없는 차이가 생기면 실패한다.
- 목록에 있던 차이가 없어져도 실패한다. 그때는 그 줄을 지운다.
"""
from __future__ import annotations

import asyncio

import pytest

from _support.lane_screen import talk
from _support.pc_tool_lanes import ASK, HANG, LISTED, PAUSE, PcLanes, RUN, event, kinds, tool_call
from app.orchestration_bridge import B62OrchestrationError

LANES = ("work", "chat")
COMMAND = "내 PC에서 `whoami` 실행해"
CARD = "문서 초안입니다.\n내 PC에서 `Remove-Item C:/tmp/a.txt` 실행해"
QUESTION, ANSWERED, FAILED = ["user:complete"], ["user:complete", "assistant:complete"], [
    "user:complete", "assistant:failed"]

FINISHED = {
    "status": 200, "ended": "complete", "waiting": False, "names_run": False, "names_conversation": True,
    "steps": ["tool_started", "tool_completed", "answer_started"], "sent_to_pc": 1, "saved": ANSWERED,
    "conversations": 1, "counted": 1, "says_done_while_open": False,
}
WAITING = {"ended": "in_progress", "waiting": True, "names_run": True, "saved": QUESTION}
NOT_SENT = {"sent_to_pc": 0, "steps": ["answer_started"]}

#: 상황: (준비, 끝난 일과 달라야 하는 칸)
RIGHT = {
    "끝남": ({}, {}),
    "글을 먼저 쓴 뒤 도구를 부름": (
        {"events": (event(delta_content="확인할게요. "), tool_call(), event(done=True))},
        {"steps": ["answer_started", "tool_started", "tool_completed"]}),
    "일하는 중": ({"script": HANG, "wait": 0.02}, {**WAITING, "steps": ["tool_started", "answer_started"]}),
    "답은 왔지만 PC 명령이 남음": (
        {"arrives": False}, {**WAITING, "steps": ["tool_started", "answer_started"]}),
    "늦게 온 결과": ({"script": HANG, "wait": 0.02}, {
        **WAITING, "steps": ["tool_started", "answer_started"], "saved": ANSWERED, "later": "completed"}),
    "실패": ({"script": ("못했어요", {"pc_outcome": "failed"})}, {
        "ended": "failed", "steps": ["tool_started", "tool_failed"]}),
    "확인 필요": ({"script": ("어느 폴더인가요?", {"pc_outcome": "needs_info"})}, {
        "ended": "needs_confirmation", "steps": ["tool_started", "answer_started"]}),
    "엔진 오류": ({"script": B62OrchestrationError("engine_unavailable", "오류", status_code=503)}, {
        "ended": "error", "steps": ["tool_started", "tool_failed"]}),
    "도중에 PC가 꺼짐": ({"reachable": False}, {
        "ended": "error", "steps": ["tool_started", "tool_failed"], "sent_to_pc": 0, "saved": FAILED}),
    "PC가 꺼져 있음": ({"online": False}, NOT_SENT),
    "건네지 않은 도구": ({"events": (tool_call("files_write"),)}, {
        "ended": "error", "steps": [], "sent_to_pc": 0, "saved": FAILED}),
    "받는 쪽이 떠남": ({"script": HANG, "leaves": True}, {
        "status": None, "ended": None, "names_conversation": False, "steps": [], "saved": QUESTION}),
    "승인을 기다리며 멈춤": ({"script": (None, PAUSE)}, {
        "ended": "paused", "steps": ["tool_started"], "saved": QUESTION}),
    "승인한 뒤": ({"script": (None, PAUSE), "decides": "approved"}, {
        "ended": "paused", "steps": ["tool_started"], "later": "approved"}),
    "거부한 뒤": ({"script": (None, PAUSE), "decides": "denied"}, {
        "ended": "paused", "steps": ["tool_started"], "saved": QUESTION, "later": "denied"}),
    "같은 요청을 다시 보냄": ({"script": HANG, "wait": 0.02, "again": True}, {
        "ended": "error", "steps": ["tool_started", "tool_failed"], "saved": QUESTION, "counted": 2}),
    "명령을 바로 실행": ({"text": COMMAND}, {**WAITING, "steps": []}),
    "같은 명령을 다시 보냄": ({"text": COMMAND, "again": True}, {
        "status": 409, "ended": "error", "names_conversation": False, "steps": [], "saved": QUESTION,
        "counted": 2}),
    "꺼진 PC에 명령": ({"text": COMMAND, "online": False}, NOT_SENT),
    "확인 카드": ({"text": CARD}, {
        "ended": "needs_confirmation", "steps": [], "sent_to_pc": 0, "saved": QUESTION}),
    "확인 카드의 네": ({"text": CARD, "yes": 1}, {
        **WAITING, "steps": [], "saved": QUESTION * 2, "counted": 2}),
    "네를 두 번": ({"text": CARD, "yes": 2}, {"sent_to_pc": 1, "counted": 3}),
}
#: 두 번째 "네"는 명령이 아니라 보통 말이다. PC 일이 늘지 않는지만 견준다.
ONLY = {"네를 두 번": {"sent_to_pc", "counted", "conversations", "says_done_while_open"}}

TWO_CONVERSATIONS = "작업 길은 PC 일이 오류로 끝나면 같은 질문을 새 대화에 한 번 더 남긴다"
TRUSTS_THE_ANSWER = "작업 길은 PC 명령이 남아 있는지 보지 않고 엔진의 답만으로 끝났다고 알린다"
LEFT_AS_FAILED = "작업 길은 PC가 일하는 중에 받는 쪽이 떠나면 새 대화에 실패로 남긴다"
CARD_YES_PRESSES = "작업 길은 이미 답한 카드의 네를 PC 일을 꼭 하라는 뜻으로 모델에게 넘긴다"
ASKED_TWICE = "승인 이어 가기는 두 길이 같이 쓰는데, 이미 남은 질문을 한 번 더 저장한다"

#: (상황, 길): (지금 다른 칸, 까닭). 고치면 줄을 지운다. 새 차이를 여기에 더해 통과시키지 않는다.
STILL_DIFFERENT = {
    ("답은 왔지만 PC 명령이 남음", "work"): (
        {"ended": "complete", "waiting": False, "names_run": False, "says_done_while_open": True,
         "steps": ["tool_started", "tool_completed", "answer_started"]}, TRUSTS_THE_ANSWER),
    ("엔진 오류", "work"): ({"conversations": 2, "saved": ANSWERED + FAILED}, TWO_CONVERSATIONS),
    ("같은 요청을 다시 보냄", "work"): ({"conversations": 2, "saved": QUESTION + FAILED}, TWO_CONVERSATIONS),
    ("받는 쪽이 떠남", "work"): ({"conversations": 2, "saved": QUESTION + FAILED}, LEFT_AS_FAILED),
    ("네를 두 번", "work"): ({"sent_to_pc": 2}, CARD_YES_PRESSES),
    ("승인한 뒤", "work"): ({"saved": QUESTION + ANSWERED}, ASKED_TWICE),
    ("승인한 뒤", "chat"): ({"saved": QUESTION + ANSWERED}, ASKED_TWICE),
}

CASES = [(situation, lane) for situation in RIGHT for lane in LANES]


async def _leave(lanes, lane):
    task = asyncio.ensure_future(lanes.frames(lane, pc_run_id=RUN))
    await asyncio.wait_for(lanes.bridge.reached.wait(), timeout=10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def _scenario(lanes, lane, plan):
    if plan.get("leaves"):
        await _leave(lanes, lane)
        return None, [], {}
    text, later = plan.get("text", ASK), {}
    status, frames = await lanes.frames(lane, text, pc_run_id=RUN)
    if plan.get("again"):
        status, frames = await lanes.frames(lane, text, pc_run_id=RUN)
    card = frames[-1][1]
    for turn in range(plan.get("yes", 0)):  # 단추를 두 번 누른 것처럼 같은 글을 그대로 다시 보낸다
        status, frames = await lanes.frames(
            lane, conversation_id=card["conversation_id"], pc_run_id=RUN[:-1] + str(turn),
            messages=talk(text, card.get("answer") or "PC 명령 확인: 실행할까요?", "네"))
    if plan.get("late"):
        await lanes.finish_late()
        found = await lanes.look_up()
        assert found["answer"] == LISTED
        later = {"later": found["status"]}
    if plan.get("decides"):
        _status, reply = await lanes.decide(plan["decides"])
        assert reply["conversation_id"] == frames[-1][1]["conversation_id"]
        later = {"later": reply["decision_status"]}
    return status, frames, later


def _observe(situation, lane):
    plan = dict(RIGHT[situation][0])
    if situation == "늦게 온 결과":
        plan["late"] = True
    script = {key: plan[key] for key in ("script", "events", "wait", "arrives") if key in plan}
    with pytest.MonkeyPatch.context() as patch:
        lanes = PcLanes(patch, **script)
        lanes.online, lanes.reachable = plan.get("online", True), plan.get("reachable", True)
        status, frames, later = asyncio.run(_scenario(lanes, lane, plan))
    name, last = frames[-1] if frames else (None, {})
    ended = {"done": last.get("turn_status") or "complete", "error": "error", "orchestration_pause": "paused"}.get(name)
    known = {row["id"] for row in lanes.db.execute("SELECT id FROM conversations")}
    open_now = lanes.db.execute(
        "SELECT COUNT(*) AS n FROM oracle_mesh_dispatch WHERE state='pending'").fetchone()["n"]
    turns = lanes.saved()
    return {
        "status": status, "ended": ended, "waiting": last.get("pc_pending") is True,
        "names_run": bool(last.get("pc_pending")) and str(last.get("run_id", "")).startswith("chat_pcq_"),
        "names_conversation": last.get("conversation_id") in known, "steps": kinds(frames),
        "sent_to_pc": len(lanes.bridge.started) + len(lanes.commands),
        "saved": [f"{role}:{state}" for turn in turns for role, _text, state in turn],
        "conversations": len(turns), "counted": lanes.gate.calls,
        "says_done_while_open": ended == "complete" and bool(open_now) and lanes.online, **later,
    }


def _right(situation):
    return {**FINISHED, **RIGHT[situation][1]}


@pytest.mark.parametrize(("situation", "lane"), CASES)
def test_a_lane_gives_the_right_result_or_is_on_the_list(situation, lane):
    found, right = _observe(situation, lane), _right(situation)
    keys = ONLY.get(situation, found)
    different = {key: found[key] for key in keys if found[key] != right[key]}
    listed, reason = STILL_DIFFERENT.get((situation, lane), ({}, ""))
    gone = sorted(set(listed) - set(different))
    assert not gone, (
        f"[{situation} / {lane}] 이제 같아진 칸: {gone}. STILL_DIFFERENT에서 지우세요. 적힌 까닭: {reason}")
    assert different == listed, (
        f"[{situation} / {lane}] 목록에 없는 차이입니다. 있어야 할 값: {({key: right[key] for key in different})}")


def test_the_list_names_only_real_cases_with_a_reason():
    assert set(STILL_DIFFERENT) <= set(CASES)
    for (situation, _lane), (listed, reason) in STILL_DIFFERENT.items():
        assert reason.strip()
        assert listed and all(_right(situation)[key] != value for key, value in listed.items())


def test_only_the_chat_lane_never_says_done_while_a_command_is_open():
    """가장 중요한 약속. 목록에 적어 넘길 수 없다."""
    for situation in RIGHT:
        assert not _observe(situation, "chat")["says_done_while_open"], situation
