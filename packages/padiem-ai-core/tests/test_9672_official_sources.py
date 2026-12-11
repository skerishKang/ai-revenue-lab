"""#9672 stage 2: official and institutional sources rank first, and the grounding rule says so.

Ranking is read from the selection `select_grounding_evidence` returns and the context
`prepare_grounding_context` assembles; no model and no network is involved.
"""
from __future__ import annotations

import pytest

from padiem_ai_core.contracts import Evidence
from padiem_ai_core.grounding_runtime import prepare_grounding_context
from padiem_ai_core.source_quality import (
    DEFAULT_AUTHORITATIVE_DOMAINS,
    MAX_DOMAIN_HINTS,
    SourceQualityPolicy,
    SourceTier,
    assess_source_quality,
    select_grounding_evidence,
)

QUERY = "기준금리 결정 내용"


def _evidence(host: str, index: int = 1) -> Evidence:
    return Evidence(
        id=f"e{index}",
        title="기준금리 결정 내용",
        url=f"https://{host}/notice/{index}",
        snippet="기준금리 결정 내용을 안내합니다.",
        retrieved_at="2026-12-01T00:00:00Z",
        provider="test",
        source_type="search",
    )


def _tier(host: str) -> tuple[SourceTier, tuple[str, ...]]:
    assessment = assess_source_quality(QUERY, _evidence(host))
    return assessment.tier, assessment.reasons


@pytest.mark.parametrize(
    "host",
    [
        "www.bok.or.kr",
        "ecos.bok.or.kr",
        "www.fss.or.kr",
        "www.nps.or.kr",
        "www.nhis.or.kr",
        "www.hira.or.kr",
        "www.comwel.or.kr",
        "www.kisa.or.kr",
        "www.lh.or.kr",
        "www.keco.or.kr",
        "www.snu.ac.kr",
        "www.kdi.re.kr",
        "www.army.mil",
    ],
)
def test_an_institutional_host_is_a_primary_source_by_default(host: str) -> None:
    tier, reasons = _tier(host)
    assert tier is SourceTier.PRIMARY
    assert "authoritative_domain_hint" in reasons


@pytest.mark.parametrize("host", ["www.moj.go.kr", "www.irs.gov", "www.gov.uk"])
def test_a_government_host_is_still_primary_by_its_pattern(host: str) -> None:
    tier, reasons = _tier(host)
    assert tier is SourceTier.PRIMARY
    assert "official_domain_pattern" in reasons


@pytest.mark.parametrize(
    "host",
    [
        "example.or.kr",
        "www.kofia.or.kr",
        "bok.or.kr.example.com",
        "notbok.or.kr",
        "ac.kr.example.com",
        "example.com",
        "blog.naver.com",
    ],
)
def test_an_unlisted_or_lookalike_host_gets_no_authority(host: str) -> None:
    tier, _ = _tier(host)
    assert tier is not SourceTier.PRIMARY


def test_an_official_source_is_listed_before_an_equally_relevant_general_one() -> None:
    items = [_evidence("news.example.com", 1), _evidence("www.bok.or.kr", 2), _evidence("blog.example.net", 3)]

    selection = select_grounding_evidence(QUERY, items)

    assert [item.id for item in selection.evidence][0] == "e2"
    assert selection.assessments[0].tier is SourceTier.PRIMARY


def test_an_official_source_outranks_a_more_relevant_blog_when_search_is_required() -> None:
    # #9672: for a must-search question the tier decides before the blended
    # score, so a strongly on-topic blog cannot outrank the institution.
    blog = Evidence(
        id="blog", title="기준금리 결정 내용 안내", url="https://blog.example.net/post/1",
        snippet="기준금리 결정 내용 전체 정리", retrieved_at="2026-12-01T00:00:00Z",
        provider="web", source_type="search",
    )
    official = Evidence(
        id="official", title="기준금리", url="https://www.bok.or.kr/notice/2",
        snippet="공지사항 안내 페이지입니다.", retrieved_at="2026-12-01T00:00:00Z",
        provider="web", source_type="search",
    )

    selection = select_grounding_evidence("기준금리 결정 내용", [blog, official])

    assert [item.id for item in selection.evidence][0] == "official"
    assert selection.assessments[0].tier is SourceTier.PRIMARY


def test_the_default_list_is_short_normalised_and_inside_the_hint_bound() -> None:
    policy = SourceQualityPolicy()
    assert policy.authoritative_domains == DEFAULT_AUTHORITATIVE_DOMAINS
    assert 0 < len(policy.authoritative_domains) <= MAX_DOMAIN_HINTS
    assert len(set(policy.authoritative_domains)) == len(policy.authoritative_domains)


def test_a_caller_hint_list_replaces_the_default_and_can_extend_it() -> None:
    own = SourceQualityPolicy(authoritative_domains=("example.or.kr",))
    assert own.authoritative_domains == ("example.or.kr",)
    extended = SourceQualityPolicy(authoritative_domains=DEFAULT_AUTHORITATIVE_DOMAINS + ("example.or.kr",))
    assert "example.or.kr" in extended.authoritative_domains
    assert "bok.or.kr" in extended.authoritative_domains


def test_the_assembled_grounding_rules_ask_for_official_sources_once_before_the_sources() -> None:
    context = prepare_grounding_context([_evidence("www.bok.or.kr")]).context

    rule = "출처가 여럿이면 공식·기관 자료를 먼저 쓰세요."
    assert context.startswith("웹 근거 사용 규칙:")
    assert context.count(rule) == 1
    assert context.index(rule) < context.index("[1] ")
