"""같은 질문을 답 만드는 다섯 길에 보내 남는 결과를 견준다. 모델은 모두 대역이다.

길: 작업(work, 화면처럼 넘기라는 답이면 채팅 길로 간다)·채팅(chat)·완성 답(completed)·
이어서 받기(continue)·Claw(claw).

``RIGHT``는 길이 하나로 합쳐졌을 때의 결과다. 이미 정한 약속을 따르고, 정한 적이 없으면 남길 길인
채팅 길의 지금 결과를 적었다. ``STILL_DIFFERENT``는 맞아서가 아니라 아직 고치지 않아서 다른 곳이다.

- 목록에 없는 차이가 생기면 실패한다.
- 목록에 있던 차이가 없어져도 실패한다. 그때는 그 줄을 지운다.
"""
from __future__ import annotations

import asyncio

import pytest

from _support.answer_lanes import (
    ANSWER, FOOTER, LANES, Lane, PART, REFUSED, UNFINISHED, prepare,
)

DONE = (ANSWER, "stop")
OLD_ANSWER = "예전 답 한 줄"
SAVED = ["user:complete", "assistant:complete"]
FAILED = ["user:complete", "assistant:failed"]
PARTIAL = ["user:complete", "assistant:partial"]

FINISHED = {
    "saved": SAVED, "conversations": 1, "footer_saved": False, "counted": 1, "model_calls": 1,
    "runs": 1, "answered": True, "names_conversation": True, "marked_cut": False,
    "can_continue": False, "save_notice": False,
}
CUT = {"saved": PARTIAL, "runs": 0, "marked_cut": True, "can_continue": True}
NOTHING_SAVED = {"saved": [], "conversations": 0, "names_conversation": False, "save_notice": True}

#: 상황: (모델이 차례로 하는 답, 끝난 답과 달라야 하는 칸)
RIGHT = {
    "끝까지 온 답": ([DONE], {}),
    "실패": ([REFUSED], {"saved": FAILED, "runs": 0, "answered": False}),
    "실패한 질문을 다시 보냄": ([REFUSED, DONE], {"counted": 2, "model_calls": 2}),
    "길이 한도에서 잘림": ([(PART, "length")], CUT),
    "끝 신호 없이 멈춤": ([(PART, "silent")], {**CUT, "answered": False}),
    "저장소가 멈춤": ([DONE], NOTHING_SAVED),
    "저장이 한 번만 실패": ([DONE], {}),
    "상태 꼬리말이 붙은 답": ([(ANSWER + FOOTER, "stop")], {}),
    "덜 끝났다고 적은 답": (
        [(PART + UNFINISHED, "stop"), (ANSWER + FOOTER, "stop")], {"model_calls": 2}),
    "달력 등록": ([DONE], {"model_calls": 0, "runs": 0}),
    "시각이 빠진 달력 등록": ([DONE], {"model_calls": 0, "runs": 0}),
    "대화를 다시 열어 이어 물음": ([DONE], {"saved": SAVED * 2, "knows_earlier": True}),
    "이전 대화 참고": ([DONE], {"saved": SAVED * 2, "conversations": 2, "knows_earlier": True}),
}
WORDS = {
    "달력 등록": "내일 오전 9시 치과 일정 등록해줘",
    "시각이 빠진 달력 등록": "내일 치과 일정 등록해줘",
}
REMEMBERS = {"대화를 다시 열어 이어 물음": "conversation_id", "이전 대화 참고": "history_reference"}
STORE_FAILURES = {"저장소가 멈춤": 99, "저장이 한 번만 실패": 1}

#: 이어서 받기는 이미 일부 답이 있는 대화에서 시작하므로, 실패해도 그 일부 답이 남는 것이 맞다.
RIGHT_WHEN_CONTINUING = {
    "실패": {"saved": PARTIAL},
    "저장소가 멈춤": {"saved": PARTIAL, "conversations": 1},
}
#: 이어서 받기에는 없는 상황.
NOT_FOR_CONTINUING = {*WORDS, *REMEMBERS, "저장이 한 번만 실패"}

NO_CUT_SIGNAL = "이 길에는 답이 끝까지 왔는지 알려 주는 값이 오지 않아 잘린 답을 끝난 답으로 저장한다"
NO_SECOND_TRY = "작업 길만 저장을 한 번 더 시도한다"
NO_SELF_CONTINUE = "덜 끝난 답을 스스로 이어 가는 것은 채팅 길뿐이다"
NO_RUN_RECORD = "이어서 받아 끝낸 답은 실행 기록에 남지 않는다"
NO_NAMED_CONVERSATION = "이어서 받기의 오류 응답은 대화 번호와 이어 받을 수 있는지를 알려 주지 않는다"
KEEPS_FOOTER = "Claw 길은 상태 꼬리말을 떼지 않고 저장한다"
TAKEN_AS_COMPLETE = {"saved": SAVED, "runs": 1, "marked_cut": False, "can_continue": False}

#: (상황, 길): (지금 다른 칸, 까닭). 고치면 줄을 지운다. 새 차이를 여기에 더해 통과시키지 않는다.
STILL_DIFFERENT = {
    ("길이 한도에서 잘림", "completed"): (TAKEN_AS_COMPLETE, NO_CUT_SIGNAL),
    ("길이 한도에서 잘림", "claw"): (TAKEN_AS_COMPLETE, NO_CUT_SIGNAL),
    ("끝 신호 없이 멈춤", "completed"): ({**TAKEN_AS_COMPLETE, "answered": True}, NO_CUT_SIGNAL),
    ("끝 신호 없이 멈춤", "claw"): ({**TAKEN_AS_COMPLETE, "answered": True}, NO_CUT_SIGNAL),
    ("저장이 한 번만 실패", "chat"): (NOTHING_SAVED, NO_SECOND_TRY),
    ("저장이 한 번만 실패", "completed"): (NOTHING_SAVED, NO_SECOND_TRY),
    ("저장이 한 번만 실패", "claw"): (NOTHING_SAVED, NO_SECOND_TRY),
    ("덜 끝났다고 적은 답", "work"): ({"model_calls": 1}, NO_SELF_CONTINUE),
    ("덜 끝났다고 적은 답", "completed"): ({"model_calls": 1}, NO_SELF_CONTINUE),
    ("덜 끝났다고 적은 답", "continue"): (
        {"model_calls": 1, "runs": 0}, NO_SELF_CONTINUE + ". " + NO_RUN_RECORD),
    ("덜 끝났다고 적은 답", "claw"): (
        {"model_calls": 1, "footer_saved": True}, NO_SELF_CONTINUE + ". " + KEEPS_FOOTER),
    ("상태 꼬리말이 붙은 답", "claw"): ({"footer_saved": True}, KEEPS_FOOTER),
    ("끝까지 온 답", "continue"): ({"runs": 0}, NO_RUN_RECORD),
    ("실패한 질문을 다시 보냄", "continue"): ({"runs": 0}, NO_RUN_RECORD),
    ("상태 꼬리말이 붙은 답", "continue"): ({"runs": 0}, NO_RUN_RECORD),
    ("저장소가 멈춤", "continue"): ({"runs": 0}, NO_RUN_RECORD),
    ("실패", "continue"): ({"names_conversation": False}, NO_NAMED_CONVERSATION),
    ("끝 신호 없이 멈춤", "continue"): (
        {"names_conversation": False, "marked_cut": False, "can_continue": False},
        NO_NAMED_CONVERSATION),
    ("저장소가 멈춤", "work"): (
        {"runs": 0}, "작업 길은 저장하지 못한 답을 실행 기록에도 남기지 않는다"),
    ("시각이 빠진 달력 등록", "work"): (
        {"model_calls": 1, "runs": 1},
        "되묻기만 하는 달력 요청은 채팅 길로 넘기지 않는다. 같은 판단이 '여행 일정 짜줘'에도 걸린다"),
    ("시각이 빠진 달력 등록", "claw"): (
        {"saved": [], "conversations": 0, "names_conversation": False, "answered": False},
        "Claw 길은 되묻는 말을 답이 아니라 오류로 돌려주고 질문을 남기지 않는다"),
    ("달력 등록", "claw"): (
        {"runs": 1}, "달력 답을 실행 기록에 남기는 길은 Claw뿐이다. 남길지 아직 정하지 않았다"),
    ("대화를 다시 열어 이어 물음", "work"): (
        {"knows_earlier": False}, "작업 길은 앞 대화를 서버에서 읽지 않고 화면이 보낸 글만 믿는다"),
}

CASES = [
    (situation, lane) for situation in RIGHT for lane in LANES
    if not (lane == "continue" and situation in NOT_FOR_CONTINUING)
]


@pytest.fixture(autouse=True)
def _owner(monkeypatch):
    prepare(monkeypatch)


def _observe(situation: str, name: str) -> dict:
    turns, _changes = RIGHT[situation]
    lane = Lane(name, turns)
    extra = {"text": WORDS[situation], "timezone": "Asia/Seoul"} if situation in WORDS else {}
    if situation in REMEMBERS:
        extra[REMEMBERS[situation]] = asyncio.run(lane.remember(OLD_ANSWER))
    if name == "continue":
        asyncio.run(lane.cut_first())
    lane.store.failures = STORE_FAILURES.get(situation, 0)
    for _ in range(2 if situation == "실패한 질문을 다시 보냄" else 1):
        if name == "claw":
            lane.send_claw(**extra)
        else:
            asyncio.run(lane.send(**extra))
    found = lane.result()
    if situation in REMEMBERS:
        found["knows_earlier"] = lane.model_saw(OLD_ANSWER)
    return found


def _right(situation: str, name: str) -> dict:
    expected = {**FINISHED, **RIGHT[situation][1]}
    if name == "continue":
        expected.update(RIGHT_WHEN_CONTINUING.get(situation, {}))
    return expected


@pytest.mark.parametrize(("situation", "lane"), CASES)
def test_a_lane_gives_the_right_result_or_is_on_the_list(situation, lane):
    found, right = _observe(situation, lane), _right(situation, lane)
    different = {key: value for key, value in found.items() if value != right[key]}
    listed, reason = STILL_DIFFERENT.get((situation, lane), ({}, ""))
    gone = sorted(set(listed) - set(different))
    assert not gone, (
        f"[{situation} / {lane}] 이제 같아진 칸: {gone}. STILL_DIFFERENT에서 지우세요. 적힌 까닭: {reason}")
    assert different == listed, (
        f"[{situation} / {lane}] 목록에 없는 차이입니다. 있어야 할 값: "
        f"{ {key: right[key] for key in different} }")


def test_the_list_names_only_real_cases_with_a_reason():
    assert set(STILL_DIFFERENT) <= set(CASES)
    for (situation, lane), (listed, reason) in STILL_DIFFERENT.items():
        assert reason.strip()
        right = _right(situation, lane)
        assert listed and all(right[key] != value for key, value in listed.items()), (situation, lane)
