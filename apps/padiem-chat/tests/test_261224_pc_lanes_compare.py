"""이전 화면의 409 인계 뒤에도 바로 채팅할 때와 같은 PC 결과가 남는다."""
from __future__ import annotations

import asyncio

import pytest

from _support.lane_screen import talk
from _support.pc_tool_lanes import ASK, HANG, LISTED, PAUSE, PcLanes, RUN, event, kinds, tool_call
from app.orchestration_bridge import B62OrchestrationError

LANES = ("handover", "chat")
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
    "건네지 않은 도구": ({"events": (tool_call("files_edit"),)}, {
        "ended": "error", "steps": [], "sent_to_pc": 0, "saved": FAILED}),
    "받는 쪽이 떠남": ({"script": HANG, "leaves": True}, {
        "status": None, "ended": None, "names_conversation": False, "steps": [], "saved": QUESTION}),
    "승인을 기다리며 멈춤": ({"script": (None, PAUSE)}, {
        "ended": "paused", "steps": ["tool_started"], "saved": QUESTION}),
    "승인한 뒤": ({"script": (None, PAUSE), "decides": "approved"}, {
        "ended": "paused", "steps": ["tool_started"], "later": "complete"}),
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
        found = await lanes.answer_late()
        assert found["answer"] == LISTED
        later = {"later": found["status"]}
    if plan.get("decides"):
        _status, reply = await lanes.decide(plan["decides"])
        assert reply["conversation_id"] == frames[-1][1]["conversation_id"]
        later = {"later": reply["decision_status"] or reply["turn_status"]}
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
def test_a_lane_gives_the_right_result(situation, lane):
    found, right = _observe(situation, lane), _right(situation)
    keys = ONLY.get(situation, found)
    assert {key: found[key] for key in keys} == {key: right[key] for key in keys}


def test_the_chat_lane_never_says_done_while_a_command_is_open():
    for situation in RIGHT:
        assert not _observe(situation, "chat")["says_done_while_open"], situation
