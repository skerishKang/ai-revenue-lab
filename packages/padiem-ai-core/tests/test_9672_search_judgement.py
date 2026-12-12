"""#9672 stage 2: the Chat search decision matches words, and everyday requests are not searched.

Every assertion reads the decision `decide_search` returns. A search is still made for a fact that
has a date on it: a rate, a price, a law, a person in office, the news, a result.
"""
from __future__ import annotations

import pytest

from padiem_ai_core.search_decision import SearchDisposition, decide_search


def _no_search(prompt: str):
    decision = decide_search(prompt)
    assert decision.disposition is SearchDisposition.NO_SEARCH, (prompt, decision)
    assert decision.requires_search is False
    assert decision.evidence_required is False
    return decision


def _must_search(prompt: str):
    decision = decide_search(prompt)
    assert decision.disposition is SearchDisposition.MUST_SEARCH, (prompt, decision)
    assert decision.evidence_required is True
    return decision


@pytest.mark.parametrize(
    "prompt",
    [
        "저녁 메뉴 추천해줘",
        "이번 주 운동 계획 세워줘",
        "지금 기분이 안 좋아",
        "다음 달 개인 운영 계획 세워줘",
        "예약어가 뭐야",
        "I know how to cook",
    ],
)
def test_the_five_reported_everyday_requests_are_not_searched(prompt: str) -> None:
    _no_search(prompt)


@pytest.mark.parametrize(
    "prompt",
    ["오늘 환율", "최저임금 2027", "현재 대통령", "어제 경기 결과"],
)
def test_a_dated_fact_keeps_being_searched_with_evidence_required(prompt: str) -> None:
    _must_search(prompt)


def test_a_plan_or_mood_request_is_named_as_such() -> None:
    assert _no_search("이번 주 운동 계획 세워줘").reason == "plan_or_daily_no_search"
    assert _no_search("지금 기분이 안 좋아").reason == "plan_or_daily_no_search"
    assert _no_search("저녁 메뉴 추천해줘").reason == "plan_or_daily_no_search"


@pytest.mark.parametrize(
    "prompt",
    [
        "knowledge base design",
        "It is snowing",
        "I live in Seoul",
        "예약어 목록 알려줘",
        "연구소 위치",
        "연구실 청소 방법",
        "오늘날 경제 상황을 설명해줘",
    ],
)
def test_a_cue_inside_another_word_is_not_a_cue(prompt: str) -> None:
    # "now" in "know", "예약" in "예약어", "연구" in "연구소", "오늘" in "오늘날".
    _no_search(prompt)


@pytest.mark.parametrize(
    "prompt",
    [
        "서울날씨 알려줘",
        "삼성전자주가 알려줘",
        "금리인상 언제까지",
        "달러환율 추이",
        "예약 가능한 시간 알려줘",
        "배송 예약됐나요",
        "서비스 장애 났어?",
        "최신 버전 알려줘",
        "이번 주말 영화 개봉 일정 알려줘",
        "when was Python 3.12 released",
        "what is the price of Bitcoin",
    ],
)
def test_the_same_words_as_words_and_in_compounds_still_search(prompt: str) -> None:
    assert decide_search(prompt).disposition is SearchDisposition.MUST_SEARCH, prompt


@pytest.mark.parametrize(
    "prompt",
    [
        "내일 여행 계획 세우는데 날씨 알려줘",
        "점심 메뉴 가격 알려줘",
        "점심 메뉴 가격표",
        "여행 계획 세우는 중인데 서울 날씨",
        "저녁 메뉴 추천해줘 현재 대통령 누구야",
    ],
)
def test_a_plan_word_does_not_hide_a_dated_fact_in_the_same_request(prompt: str) -> None:
    assert decide_search(prompt).disposition is SearchDisposition.MUST_SEARCH, prompt


def test_an_explicit_search_request_wins_over_an_everyday_word() -> None:
    decision = decide_search("검색해서 저녁 메뉴 추천해줘")
    assert decision.disposition is SearchDisposition.MUST_SEARCH
    assert decision.reason == "explicit_search_request"


@pytest.mark.parametrize(
    "prompt",
    [
        "광주에서 가족 식사 장소 추천해줘",
        "서울 맛집 추천해줘",
        "근처 카페 추천해줘",
        "주말 여행 계획 짜줘 근처 맛집 추천해줘",
    ],
)
def test_a_recommendation_of_a_place_is_still_verified(prompt: str) -> None:
    decision = decide_search(prompt)
    assert decision.disposition is SearchDisposition.SHOULD_SEARCH, prompt
    assert decision.evidence_required is True


@pytest.mark.parametrize(
    "prompt",
    [
        "좋은 책 추천해줘",
        "강아지 이름 추천해줘",
        "휴대폰 두 모델 비교해줘",
        "Please recommend a good book",
        "I need to compare two ideas",
    ],
)
def test_a_recommendation_or_comparison_alone_is_not_a_search_signal(prompt: str) -> None:
    _no_search(prompt)


@pytest.mark.parametrize(
    "prompt",
    ["이 연구 결과가 사실이야?", "두 서비스의 지원 정책을 비교해줘", "소득세 법령 알려줘"],
)
def test_a_request_to_verify_a_fact_still_asks_for_evidence(prompt: str) -> None:
    decision = decide_search(prompt)
    assert decision.disposition is SearchDisposition.SHOULD_SEARCH, prompt
    assert decision.evidence_required is True


def test_a_result_needs_a_day_word_and_an_event() -> None:
    assert _must_search("어제 야구 경기 결과 알려줘").reason == "recent_event_result"
    # The user's own meeting is not an event of that kind, and an undated result may be history.
    _no_search("어제 회의 결과 정리해줘")
    _no_search("선거 결과 알려줘")


def test_a_bare_freshness_statement_still_may_continue_without_evidence() -> None:
    # The plan and mood guard does not turn every date word into "no search".
    decision = decide_search("오늘은 집에 있을 거야.")
    assert decision.disposition is SearchDisposition.MUST_SEARCH
    assert decision.evidence_required is False


@pytest.mark.parametrize(
    "prompt",
    [
        "올해 거래처 연말 감사 인사 메일 좀 써줘",
        "거래처 연말 감사 메일 초안",
        "사내 송년회 개회 인사말 짧게 써줘",
        "거절 이유를 메일로 정중하게 다듬어줘",
        "직원들한테 보낼 공지 짧게 써줘",
        "카톡 인사 문자 하나 써 줘",
        "거래처 담당자님께 보낼 연말 감사 인사 메일 좀 써줘. 올해 거래 고맙다는 내용으로 써줘",
        "새해 인사 카드 하나 써줘",
        "행사 축사 초안 써줘",
    ],
)
def test_a_writing_object_with_a_writing_verb_is_not_searched(prompt: str) -> None:
    # #9672: the writing target and the writing request in one sentence decide,
    # words in between ("좀", "하나", "짧게") do not break the pair, and a date
    # word that only dates the draft does not force a search either.
    decision = _no_search(prompt)
    assert decision.reason == "writing_request_no_search"


@pytest.mark.parametrize(
    "prompt",
    [
        "인사 메일 예절 최신 뉴스 알려줘",
        "공지 메일 최신 버전 알려줘",
    ],
)
def test_a_writing_pair_with_a_fact_word_still_searches(prompt: str) -> None:
    _must_search(prompt)


@pytest.mark.parametrize(
    "prompt",
    [
        "오늘 환율로 견적 메일 써줘",
        "환율로 견적 메일 써줘",
        "현직 대통령 직책을 넣은 소개 메일 써줘",
    ],
)
def test_writing_that_consumes_a_current_fact_still_searches(prompt: str) -> None:
    # A drafting verb is not an information-request marker. The rate or office
    # holder used as source material keeps the web-evidence path.
    _must_search(prompt)


@pytest.mark.parametrize(
    "prompt",
    [
        "소득세 법령에 맞춰 안내 메일 써줘",
        "소득세 법령 설명을 바탕으로 이 문장을 다듬어줘",
    ],
)
def test_public_law_used_in_writing_keeps_search_verification(prompt: str) -> None:
    # Public-law verification was and remains SHOULD_SEARCH; drafting cannot
    # bypass it. NEWS/rate/office-holder cases above keep their stronger class.
    decision = decide_search(prompt)
    assert decision.disposition is SearchDisposition.SHOULD_SEARCH, (prompt, decision)
    assert decision.requires_search is True
    assert decision.evidence_required is True


@pytest.mark.parametrize(
    "prompt",
    [
        "우리 회사 휴가 규정에 대한 안내 메일 써줘",
        "자료에 붙은 출처 표시를 지우고 문장을 다듬어줘",
    ],
)
def test_private_policy_and_supplied_text_do_not_become_web_queries(prompt: str) -> None:
    _no_search(prompt)


def test_source_bound_task_cannot_hide_a_public_law_lookup() -> None:
    decision = decide_search("소득세 법령을 요약해줘", task_id="summarize")
    assert decision.disposition is SearchDisposition.SHOULD_SEARCH
    assert decision.reason == "external_fact_verification"


def test_a_year_end_tax_change_still_searches_without_evidence_required() -> None:
    # 종전 판정 그대로: 올해 신선도 단어로 검색하되, 근거 없으면 정상 답으로 계속할 수 있다.
    decision = decide_search("올해 연말정산 바뀐 거 정리해줘")
    assert decision.disposition is SearchDisposition.MUST_SEARCH
