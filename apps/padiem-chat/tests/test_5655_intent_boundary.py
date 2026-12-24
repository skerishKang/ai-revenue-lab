"""#5655: meeting-minutes and activity-book prompts must not be misclassified as
native calendar operations.

Regression focus: prompts containing incidental calendar vocabulary ("일정",
"생성", dates) inside writing tasks must reach general chat, while genuine
calendar create/read requests keep working.
"""
from __future__ import annotations

import asyncio
import sys

import pytest

sys.path.insert(0, ".")

from _support.lane_screen import freeze, talk
from app.native_calendar_turn import calendar_turn


@pytest.fixture(autouse=True)
def _early_morning(monkeypatch):
    freeze(monkeypatch, "2026-12-24T08:00")


def _parse(text, timezone_name="Asia/Seoul"):
    turn = calendar_turn(talk(text), timezone_name=timezone_name, util_scope=None)
    return {"op": turn.op, "args": turn.plan.get("args", {})}


MEETING_PROMPT = (
    "다음 회의 내용을 정리해 주세요.\n\n"
    "회의명: 2026 Q4 Community Planning\n"
    "참석자: CEO, PM, Community Lead\n"
    "회의 내용:\nDiscussed community sharing event plan, budget, and next quarter goals.\n\n"
    "다음 항목으로 정리해 주세요:\n"
    "1. 회의 요약 (3-5문장)\n"
    "2. 주요 논의사항 (bullet)\n"
    "3. 결정사항 (bullet)\n"
    "4. 후속 업무 (담당자/일정이 원문에 있으면 포함)\n"
    "5. 미해결 사항"
)

BOOK_PROMPT = (
    "다음은 사용자가 선택한 활동 기록 본문입니다. 각 기록의 이름을 출처로 유지하세요.\n\n"
    "[기록: 2026 Q4 Community Planning.txt]\n회의 요약: ...\n\n"
    "위 기록을 바탕으로 다음을 생성해 주세요:\n"
    "1. 책/활동집 제목 후보 3개\n"
    "2. 목차 (5-8장)\n"
    "3. 각 장별 원고 초안 (200-400자)\n"
    "4. 마무리 인사\n\n"
    "주의: 원본 기록에 없는 사건, 날짜, 발언을 사실처럼 추가하지 마세요."
)


def test_meeting_prompt_is_not_calendar():
    assert _parse(MEETING_PROMPT)["op"] == "none"


def test_book_prompt_is_not_calendar():
    assert _parse(BOOK_PROMPT)["op"] == "none"


def test_calendar_create_still_works():
    assert _parse("내일 오전 9시 회의 일정 등록해줘")["op"] == "create_appointment"


def test_calendar_read_still_works():
    assert _parse("이번 주 일정 보여줘")["op"] == "read"


def test_calendar_clarify_date_still_works():
    assert _parse("일정 등록해줘")["op"] == "clarify"


def test_calendar_clarify_range_still_works():
    assert _parse("일정 보여줘")["op"] == "clarify"


def test_general_chat_still_none():
    assert _parse("안녕하세요")["op"] == "none"


# ── #9613: an action word alone must not route a general request into the
# calendar flow. Code/document asks that mention search/delete/add/edit stay
# general; genuine calendar asks (object + action) keep the calendar flow.
@pytest.mark.parametrize(
    "prompt",
    [
        "검색·삭제 기능이 있는 파이썬 코드 100줄 써줘",
        "검색 기능이 있는 파이썬 코드 써줘",
        "삭제 기능이 있는 앱 코드 작성해줘",
        "추가·수정 기능이 있는 문서 만들어줘",
        "검색·삭제·추가·수정 기능 있는 코드",
        "검색 삭제 추가 수정 코드",
    ],
)
def test_action_word_only_prompts_stay_general(prompt):
    assert _parse(prompt)["op"] == "none", prompt
    assert _parse(prompt, None)["op"] == "none", prompt


@pytest.mark.parametrize(
    "prompt, expected",
    [
        ("내일 3시 회의 잡아줘", "create_appointment"),
        ("다음 주 금요일 일정 삭제해줘", "guide"),
        ("이번 주 일정 검색", "read"),
        ("내일 회의 잡아줘", "clarify"),
        ("캘린더에 일정 추가해줘", "clarify"),
    ],
)
def test_real_calendar_prompts_keep_calendar_flow(prompt, expected):
    assert _parse(prompt)["op"] == expected, prompt


# ── #9629: a particle hanging off the date/time words must not stay in the
# extracted title ("3시에" must not leave a bare "에" in front of the title).
@pytest.mark.parametrize(
    "prompt, title",
    [
        ("내일 오후 3시에 회의 일정 추가해줘", "회의 일정"),
        ("내일 오후 3시에는 회의 일정 추가해줘", "회의 일정"),
        ("내일 오후 3시부터 회의 일정 추가해줘", "회의 일정"),
        ("모레 오후 2시부터 회의 일정 추가해줘", "회의 일정"),
        ("내일 오후 3시 30분에 회의 일정 추가해줘", "회의 일정"),
        ("내일 오후 3:30에 회의 일정 추가해줘", "회의 일정"),
        ("내일 오후 3:30부터 회의 일정 추가해줘", "회의 일정"),
        ("내일에 오후 3시에 회의 일정 추가해줘", "회의 일정"),
        ("오늘 오전 9시에 스터디 약속 잡아줘", "스터디 약속"),
        ("내일 오후 3시 회의 일정 추가해줘", "회의 일정"),
        ("내일 오전 9시 회의 일정 등록해줘", "회의"),
        ("다음 주 월요일 오후 2시에 회의 일정 추가해줘", "회의 일정"),
        ("내일 오후 3시에 팀 회의 일정 추가해줘", "팀 회의 일정"),
    ],
)
def test_title_keeps_no_leftover_particle(prompt, title):
    parsed = _parse(prompt)
    assert parsed["op"] == "create_appointment", parsed
    assert parsed["args"]["title"] == title, prompt


def test_reworded_meeting_prompts_are_not_calendar():
    variants = [
        "회의록 작성해줘",
        "회의 내용 요약해 주세요",
        "회의록을 만들어 주세요",
        "오늘 회의 정리해줘",
    ]
    for v in variants:
        assert _parse(v)["op"] == "none", v


def test_reworded_book_prompts_are_not_calendar():
    variants = [
        "활동집 만들어줘",
        "활동집 초안 작성해줘",
        "책 초안 만들어 주세요",
    ]
    for v in variants:
        assert _parse(v)["op"] == "none", v


from contextlib import contextmanager


@contextmanager
def _client():
    from test_4745_native_calendar_chat_claw_routes import client_factory

    with client_factory() as c:
        from test_4379_b62_owner_model_context import CaptureCompleted

        c.app.state.b14_client = CaptureCompleted()
        c.app.state.usage_gate_enforced = False
        yield c


@pytest.mark.parametrize("prompt", [MEETING_PROMPT, BOOK_PROMPT])
def test_chat_route_does_not_return_calendar_clarification(prompt):
    with _client() as c:
        r = c.post(
            "/api/chat",
            json={"messages": [{"role": "user", "content": prompt}], "timezone": "Asia/Seoul"},
            headers={"Origin": "https://chat.example.test"},
        )
        assert r.status_code == 200, r.text
        body = r.text
        assert "시작 시간을 알려주세요" not in body
        assert "일정 날짜를 더 구체적으로" not in body
        assert "조회할 일정 범위" not in body
        assert "시간대(예: Asia/Seoul)" not in body
        assert "Completed response" in body


def test_chat_route_calendar_create_still_works():
    with _client() as c:
        r = c.post(
            "/api/chat",
            json={"messages": [{"role": "user", "content": "내일 오전 9시 회의 일정 등록해줘"}], "timezone": "Asia/Seoul"},
            headers={"Origin": "https://chat.example.test"},
        )
        assert r.status_code == 200, r.text
        assert "일정을 등록" in r.text


# ── #5655 residual: the shipped meeting template carries the noun "일정" in its
# own instruction line, so any pasted meeting text with a read/create verb
# re-enters the native-calendar branch. More keyword tuning cannot close that,
# because the user text is not ours to control. The utility declares which tool
# it is, and the declared request never reaches the calendar branch at all.

def _shipped_meeting_prompt(user_text: str) -> str:
    """Mirror of static/util-menu.js buildMeeting() gen() (lines 828-829)."""
    return (
        "회의 내용을 정리해 주세요.\n"
        f"회의 내용:\n{user_text}\n\n"
        "다음 항목으로 정리해 주세요:\n"
        "1. 회의 요약 (3-5문장)\n"
        "2. 주요 논의사항 (bullet)\n"
        "3. 결정사항 (bullet)\n"
        "4. 후속 업무 (담당자/일정이 원문에 있으면 포함)\n"
        "5. 미해결 사항"
    )


@pytest.mark.parametrize(
    "user_text",
    ["안건 세 개 확인했습니다.", "예산안 추가 논의.", "다음 회차 등록 요청"],
)
def test_template_calendar_vocabulary_no_longer_reaches_the_calendar(user_text):
    """Incidental calendar words are not a request, even without the declared utility."""
    for timezone_name in (None, "Asia/Seoul"):
        assert _parse(_shipped_meeting_prompt(user_text), timezone_name)["op"] == "none"


def test_meeting_text_without_a_calendar_verb_was_never_hijacked():
    assert _parse(_shipped_meeting_prompt("차기 일정 조율 필요."), None)["op"] == "none"


@pytest.mark.parametrize("util", ["speech", "sns", "meeting"])
@pytest.mark.parametrize(
    "user_text",
    ["안건 세 개 확인했습니다.", "예산안 추가 논의.", "운영위원회 일정 확인 후 추가 안건 등록"],
)
def test_declared_util_request_never_takes_the_calendar_branch(util, user_text):
    with _client() as c:
        r = c.post(
            "/api/chat",
            json={
                "messages": [{"role": "user", "content": _shipped_meeting_prompt(user_text)}],
                "tier": "free",
                "util": util,
            },
            headers={"Origin": "https://chat.example.test"},
        )
        assert r.status_code == 200, r.text
        for calendar_answer in (
            "시간대(예: Asia/Seoul)",
            "일정 날짜를 더 구체적으로",
            "시작 시간을 알려주세요",
            "조회할 일정 범위",
        ):
            assert calendar_answer not in r.text, (util, user_text, calendar_answer)
        assert "Completed response" in r.text
        # A declared utility request must not read or write calendar state either.
        from test_4745_native_calendar_chat_claw_routes import _appointments

        assert not asyncio.run(_appointments(c.app))


@pytest.mark.parametrize("util", ["calendar", "pdfmd", "admin", "", "MEETING", 123, None])
def test_invalid_util_scope_is_refused_before_any_model_call(util):
    with _client() as c:
        r = c.post(
            "/api/chat",
            json={
                "messages": [{"role": "user", "content": _shipped_meeting_prompt("안건 확인.")}],
                "util": util,
            },
            headers={"Origin": "https://chat.example.test"},
        )
        assert r.status_code == 422, r.text
        assert "유틸 업무 식별자" in r.text


def test_util_scope_is_a_routing_label_only():
    """The label cannot widen the request: an unknown field is still refused."""
    from app.request_contract import BrowserRequestError, _validate_payload_parts

    payload = {"messages": [{"role": "user", "content": "정리해 주세요"}], "util": "meeting"}
    _validate_payload_parts(payload)
    with pytest.raises(BrowserRequestError, match="지원하지 않는 요청 항목"):
        _validate_payload_parts({**payload, "role": "system"})
    with pytest.raises(BrowserRequestError, match="유틸 업무 식별자"):
        _validate_payload_parts({**payload, "util": "calendar"})


def test_absent_util_scope_keeps_today_plain_chat_behaviour():
    """No util field, no behavioural change: the calendar branch stays reachable."""
    with _client() as c:
        r = c.post(
            "/api/chat",
            json={
                "messages": [{"role": "user", "content": "내일 오전 9시 회의 일정 등록해줘"}],
                "timezone": "Asia/Seoul",
            },
            headers={"Origin": "https://chat.example.test"},
        )
        assert r.status_code == 200, r.text
        assert "일정을 등록" in r.text
