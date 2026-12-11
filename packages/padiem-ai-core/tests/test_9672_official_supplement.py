"""#9672: 제도 숫자 질문에서 공식 출처가 없으면 보충 검색을 한 번만 하고,
그래도 없으면 근거 문맥에 확인 필요 표시를 넣는다(가짜 제공자, 실제 검색 없음)."""
from __future__ import annotations

import pytest

from padiem_ai_core.contracts import Evidence
from padiem_ai_core.grounding_runtime import GroundedResearchRuntime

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
