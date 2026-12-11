"""#9672: 제도 숫자 질문에서 공식 출처가 없으면 보충 검색을 한 번만 하고,
그래도 없으면 근거 문맥에 확인 필요 표시를 넣는다(가짜 제공자, 실제 검색 없음).

후속(566 재확인): Chat 자동 근거 경로(prepare_search_grounding)도 같은 보충
검색을 타는지, 보충 검색어에 공식 도메인 제한(site:)이 붙는지, 원래 질문과
낱말이 안 겹치는 공식 페이지도 맨 앞에 오는지, 근거 0건이면 확인 필요
문맥이 모델에 가는지 고정한다."""
from __future__ import annotations

import pytest

from padiem_ai_core.contracts import Evidence
from padiem_ai_core.grounding_runtime import GroundedResearchRuntime
from padiem_ai_core.search_preparation import prepare_search_grounding

OFFICIAL_MISSING_NOTE = "공식 출처가 포함되지 않았으니 수치는 공식 기관에서 확인이 필요하다고 표시하세요"
RATE_QUERY = "국민연금 사업주 부담 요율 2026 검색해서 알려줘"


def _evidence(host: str, index: int, title: str, snippet: str) -> Evidence:
    return Evidence(
        id=f"e{index}",
        title=title,
        url=f"https://{host}/p{index}",
        snippet=snippet,
        retrieved_at="2026-12-01T00:00:00Z",
        provider="web",
        source_type="search",
    )


BLOG = _evidence("blog.example.net", 1, "국민연금 사업주 부담 요율 정리", "국민연금 사업주 부담 요율 안내 글입니다.")
OFFICIAL = _evidence("www.nps.or.kr", 2, "국민연금 요율 안내", "국민연금 보험료율과 사업주 부담 안내입니다.")


class FakeProvider:
    """호출 순서대로 미리 정한 결과를 돌려주고, 호출을 센다."""

    def __init__(self, *rounds: list[Evidence]):
        self.rounds = [list(r) for r in rounds]
        self.queries: list[str] = []

    async def search(self, query: str, limit: int = 5) -> list[Evidence]:
        self.queries.append(query)
        round_items = self.rounds.pop(0) if self.rounds else []
        return list(round_items)[:limit]


async def _prepare(provider: FakeProvider, query: str):
    runtime = GroundedResearchRuntime(provider)
    return await runtime.prepare_search(
        query,
        additional_system_context="",
        max_total_context_chars=100000,
    )


async def test_institutional_question_gets_one_supplementary_official_search():
    provider = FakeProvider([BLOG], [OFFICIAL])

    prepared = await _prepare(provider, RATE_QUERY)

    assert len(provider.queries) == 2
    assert "국민연금공단" in provider.queries[1]
    assert prepared.evidence[0].id == "e2"
    assert OFFICIAL_MISSING_NOTE not in prepared.context


async def test_institutional_question_without_official_source_is_marked_once():
    provider = FakeProvider([BLOG], [BLOG])

    prepared = await _prepare(provider, RATE_QUERY)

    assert len(provider.queries) == 2
    assert prepared.context.count(OFFICIAL_MISSING_NOTE) == 1


async def test_four_insurances_question_names_all_three_institutions_once():
    provider = FakeProvider([BLOG], [OFFICIAL])

    await _prepare(provider, "4대보험 요율 표로 정리해줘")

    assert len(provider.queries) == 2
    supplement = provider.queries[1]
    for name in ("국민연금공단", "국민건강보험공단", "근로복지공단"):
        assert name in supplement
    assert supplement.count("공식") == 1


async def test_institutional_question_without_a_named_institution_says_official_once():
    income_blog = _evidence("blog.example.net", 4, "올해 기준 중위소득 정리", "기준 중위소득 안내 글입니다.")
    provider = FakeProvider([income_blog], [income_blog])

    await _prepare(provider, "올해 기준 중위소득 알려줘")

    assert len(provider.queries) == 2
    assert provider.queries[1].count("공식") == 1
    assert provider.queries[1].endswith("공식")


async def test_non_institutional_question_gets_no_supplementary_search():
    weather_blog = _evidence("blog.example.net", 3, "오늘 날씨 안내", "오늘 날씨 정리 글입니다.")
    provider = FakeProvider([weather_blog])

    prepared = await _prepare(provider, "오늘 서울 날씨 알려줘")

    assert len(provider.queries) == 1
    assert OFFICIAL_MISSING_NOTE not in prepared.context


FOUR_INSURANCES_QUERY = "4대보험 요율 검색해서 표로 정리해줘"
# 기관 페이지는 사용자의 낱말("4대보험")을 그대로 쓰지 않는다: 제목·요약이
# 원래 질문과 정확히 겹치는 낱말이 없어 종전 관련도 게이트에서는 탈락했다.
OFFICIAL_LOW_MATCH = _evidence(
    "www.nps.or.kr", 5, "국민연금 보험료율 안내", "국민연금 보험료율과 사업주 부담 안내입니다."
)


async def _prepare_chat_lane(provider: FakeProvider, query: str):
    return await prepare_search_grounding(
        provider, query, additional_system_context="", max_total_context_chars=100000,
    )


async def test_chat_lane_supplements_once_with_site_restriction_and_leads_official():
    provider = FakeProvider([BLOG], [OFFICIAL_LOW_MATCH])

    prepared = await _prepare_chat_lane(provider, FOUR_INSURANCES_QUERY)

    assert len(provider.queries) == 2
    supplement = provider.queries[1]
    for host in ("site:nps.or.kr", "site:nhis.or.kr", "site:comwel.or.kr"):
        assert host in supplement
    for name in ("국민연금공단", "국민건강보험공단", "근로복지공단"):
        assert name in supplement
    assert supplement.count("공식") == 1
    assert prepared.evidence[0].url.startswith("https://www.nps.or.kr/")
    assert OFFICIAL_MISSING_NOTE not in prepared.context


async def test_chat_lane_without_official_source_marks_note_once():
    provider = FakeProvider([BLOG], [BLOG])

    prepared = await _prepare_chat_lane(provider, FOUR_INSURANCES_QUERY)

    assert len(provider.queries) == 2
    assert prepared.context.count(OFFICIAL_MISSING_NOTE) == 1


async def test_chat_lane_can_opt_out_of_the_supplementary_search():
    # B66의 "턴당 공개 쿼리 하나" 계약처럼 한 번의 호출만 허용하는 경로는 끈다.
    provider = FakeProvider([BLOG], [OFFICIAL_LOW_MATCH])

    prepared = await prepare_search_grounding(
        provider,
        FOUR_INSURANCES_QUERY,
        additional_system_context="",
        max_total_context_chars=100000,
        official_supplement=False,
    )

    assert len(provider.queries) == 1
    assert prepared.evidence[0].id == "e1"
    assert OFFICIAL_MISSING_NOTE not in prepared.context


async def test_chat_lane_zero_evidence_returns_confirmation_context_not_bare_answer():
    provider = FakeProvider()

    prepared = await _prepare_chat_lane(provider, FOUR_INSURANCES_QUERY)

    assert len(provider.queries) == 2
    assert prepared.evidence == ()
    assert OFFICIAL_MISSING_NOTE in prepared.context


async def test_runtime_lane_low_match_official_page_still_leads():
    provider = FakeProvider([BLOG], [OFFICIAL_LOW_MATCH])

    prepared = await _prepare(provider, FOUR_INSURANCES_QUERY)

    assert len(provider.queries) == 2
    assert prepared.evidence[0].url.startswith("https://www.nps.or.kr/")
    assert OFFICIAL_MISSING_NOTE not in prepared.context


async def test_runtime_lane_zero_evidence_synthesizes_from_confirmation_context():
    provider = FakeProvider()
    contexts: list[str] = []

    async def synthesizer(context: str) -> str:
        contexts.append(context)
        return "확인 필요 답변"

    runtime = GroundedResearchRuntime(provider)
    result = await runtime.run_search(
        FOUR_INSURANCES_QUERY,
        synthesizer=synthesizer,
        additional_system_context="",
        max_total_context_chars=100000,
    )

    assert len(provider.queries) == 2
    assert result.prepared.evidence == ()
    assert len(contexts) == 1
    assert OFFICIAL_MISSING_NOTE in contexts[0]
