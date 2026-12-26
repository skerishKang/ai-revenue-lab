"""#9655 chart card guide: which questions carry it, on both Chat routes.

The guide is added after the card guide every declared turn already carries, and
only when the user's own request asks for a chart. No model is called.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from _support import a2ui_card_routes_261224 as routes  # noqa: E402
from app.card_guides import declared_card_guide, wants_chart  # noqa: E402
from padiem_ai_core.dispatch_preinstruction import CHART_CARD_GUIDE, MAIL_CARD_GUIDE  # noqa: E402

WANTED = [
    "매출 추이를 그래프로", "월별로 보여 줘", "이걸 분기별로 보여 주세요", "월별 매출 보여줘", "최근 매출 추이 보여줘",
    "막대 그래프로 그려 줘", "지점별 매출을 원 그래프로 보여 주세요", "월별 매출 그래프 좀 그려줘", "표 말고 그래프로 보여줘",
    "막대그래프 말고 선 그래프로 그려줘", "표와 그래프로 정리해 줘", "이 자료 시각화해 줘", "메일 발송 건수를 그래프로 보여 줘",
    "아래 숫자로 그래프 그려줘\n1월 10\n2월 20", "1월 10\n2월 20\n이걸 차트로",
    "Show monthly sales as a chart", "Draw a bar chart of these numbers", "show me the sales trend",
]
NOT_WANTED = [
    "안녕하세요", "요금제 비교해 줘", "표로 비교해줘", "월별 매출을 표로 보여 줘", "그래프 말고 표로 보여 줘",
    "거래처에 보낼 메일 초안 써 줘", "그래프를 넣어서 답장 메일 써 줘", "오늘 일정 보여 줘", "월별 일정 보여 줘",
    "그래프 이론이 뭐야?", "엑셀에서 그래프 그리는 방법 알려 줘", "파이썬으로 차트 그리는 코드 짜 줘", "음악 차트 1위 알려줘",
    "계획 변화 보여줘", "이 문서 요약해 줘\n본문에 그래프로 나타낸 매출\n끝", "What is a graph database?",
    "without a chart, summarize the sales", "write an email with a chart", "",
]


@pytest.mark.parametrize("text", WANTED)
def test_a_chart_request_is_recognised(text):
    assert wants_chart(text) is True


@pytest.mark.parametrize("text", NOT_WANTED)
def test_other_requests_are_left_alone(text):
    assert wants_chart(text) is False


def test_an_attached_file_makes_a_period_request_a_chart_request():
    assert wants_chart("월별 자료 보여 줘") is False
    assert wants_chart("월별 자료 보여 줘", attached=True) is True
    assert wants_chart("월별 자료를 표로 보여 줘", attached=True) is False
    assert wants_chart(None) is False


def _raw(text, **extra):
    return {"messages": [{"role": "user", "content": text}], "a2ui_cards": True, **extra}


def test_one_switch_turns_every_card_guide_off(monkeypatch):
    monkeypatch.delenv("PADIEM_CHAT_A2UI_CARDS_ENABLED", raising=False)
    assert declared_card_guide(_raw("표로 비교해줘")) == MAIL_CARD_GUIDE
    assert declared_card_guide(_raw("매출 추이를 그래프로")) == MAIL_CARD_GUIDE + "\n" + CHART_CARD_GUIDE
    assert declared_card_guide({"messages": [{"role": "user", "content": "매출 추이를 그래프로"}]}) == ""
    monkeypatch.setenv("PADIEM_CHAT_A2UI_CARDS_ENABLED", "off")
    assert declared_card_guide(_raw("매출 추이를 그래프로")) == ""


def test_the_latest_user_message_decides():
    raw = {"a2ui_cards": True, "messages": [
        {"role": "user", "content": "매출 추이를 그래프로"}, {"role": "assistant", "content": "네"},
        {"role": "user", "content": "고마워"}]}
    assert declared_card_guide(raw) == MAIL_CARD_GUIDE


def test_the_guide_asks_for_received_numbers_only_and_its_example_is_a_chart():
    assert "받은 자료나 답에 있는 숫자만 쓰고, 없는 값은 만들지 말고 비워 두세요" in CHART_CARD_GUIDE
    surface = json.loads(CHART_CARD_GUIDE.split("```a2ui\n")[1].rsplit("\n```", 1)[0])["createSurface"]
    chart = {item["id"]: item for item in surface["components"]}["chart"]
    assert chart["component"] == "Chart"
    assert len(chart["categories"]) == len(chart["series"][0]["values"])


@pytest.mark.parametrize("stream", [False, True], ids=["completed", "stream"])
@pytest.mark.parametrize("question, expected", [("매출 추이를 그래프로", 1), ("표로 비교해줘", 0)])
def test_both_routes_carry_the_guide_only_for_a_chart_question(monkeypatch, stream, question, expected):
    systems = routes.run_in_thread(
        lambda: routes.chat_route_systems(monkeypatch, declared=True, question=question, stream=stream))
    assert systems and all(system.count(MAIL_CARD_GUIDE) == 1 for system in systems)
    assert all(system.count(CHART_CARD_GUIDE) == expected for system in systems)
