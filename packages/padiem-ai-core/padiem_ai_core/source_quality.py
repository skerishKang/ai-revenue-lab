"""Deterministic source-quality selection for grounded web evidence.

This module ranks and filters retrieved evidence before it becomes model context.
It does not claim that a source is true or false, does not replace claim-level
verification, and does not grant tool/provider authority.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import re
from typing import Sequence
from urllib.parse import urlsplit

from .contracts import Evidence
from .search_decision import SearchDecision, SearchDisposition, decide_search
from .web_runtime import normalize_public_url

MAX_QUALITY_CANDIDATES = 32
MAX_DOMAIN_HINTS = 64
MAX_SELECTED_SOURCES = 10

# #9672: the default list of official and institutional hosts, ranked as primary sources.
#
# ``.go.kr`` and ``.gov`` (and ``gov.xx``) are not listed: `_is_generic_official_domain` already ranks
# them primary, with the same score. The list stays narrow on purpose: every entry makes a whole
# domain outrank general sites.
#   * ``mil``, ``ac.kr`` (universities), ``re.kr`` (research institutes): a registry-controlled
#     suffix that only that kind of institution can hold.
#   * the public institutions below hold a ``.or.kr`` host, a suffix that anyone can register, so
#     each is named by host. Add a host here only after checking its operator.
DEFAULT_AUTHORITATIVE_DOMAINS = (
    "mil",
    "ac.kr",
    "re.kr",
    "bok.or.kr",  # 한국은행
    "fss.or.kr",  # 금융감독원
    "nps.or.kr",  # 국민연금공단
    "nhis.or.kr",  # 국민건강보험공단
    "hira.or.kr",  # 건강보험심사평가원
    "comwel.or.kr",  # 근로복지공단
    "kisa.or.kr",  # 한국인터넷진흥원
    "lh.or.kr",  # 한국토지주택공사
    "keco.or.kr",  # 한국환경공단
)

# Display names for the listed hosts, picked from the same list when a
# supplementary official search needs an institution name (#9672).
INSTITUTION_NAMES = {
    "bok.or.kr": "한국은행",
    "fss.or.kr": "금융감독원",
    "nps.or.kr": "국민연금공단",
    "nhis.or.kr": "국민건강보험공단",
    "hira.or.kr": "건강보험심사평가원",
    "comwel.or.kr": "근로복지공단",
    "kisa.or.kr": "한국인터넷진흥원",
    "lh.or.kr": "한국토지주택공사",
    "keco.or.kr": "한국환경공단",
}

_TOKEN_RE = re.compile(r"[0-9A-Za-z가-힣][0-9A-Za-z가-힣._+-]*", re.UNICODE)

# #4469: a Korean request fuses its postposition onto the entity ("Meta의",
# "결과를"). The exact token comparison then compares "meta의" with the page
# token "meta" and never matches, so every retrieved source scores relevance 0
# and the turn fails closed even though the sources are on topic. Splitting a
# mixed script token at its script boundary and removing a trailing Korean
# postposition restores the subject of the request on both sides of the
# comparison.
#
# This is a normalisation step only. No substring matching is introduced: a
# query token still has to equal a page token, so a Korean entity such as
# `파디엠` never becomes relevant through the shorter `디엠`.
_SCRIPT_RUN_RE = re.compile(r"[0-9A-Za-z][0-9A-Za-z._+-]*|[가-힣]+")
_HANGUL_RE = re.compile(r"[가-힣]")

# Closed-class Korean postpositions (조사), longest first so that a compound
# form is removed before its shorter suffix.
_KOREAN_POSTPOSITIONS = (
    "에서는", "에게서", "한테서", "께서는", "이라고", "라고", "이라는", "라는",
    "까지", "부터", "에게", "한테", "께서", "에서", "으로", "로서", "처럼",
    "보다", "하고", "이나", "나마", "라도", "에는", "에도", "이라",
    "은", "는", "이", "가", "을", "를", "의", "에", "도", "만", "로", "와", "과",
)

# A stripped token keeps at least two characters, so a real word that merely
# ends like a postposition ("추가", "마을", "수도", "있다") is never truncated.
_MIN_STRIPPED_TOKEN_LEN = 2

# These are retrieval-language/freshness cues rather than subject-matter terms.
# Keeping them out of relevance scoring prevents a result from passing merely
# because both the query and page say e.g. "current" or "latest".
_QUERY_STOPWORDS = frozenset(
    {
        "현재",
        "지금",
        "오늘",
        "최신",
        "최근",
        "요즘",
        "검색",
        "검색해",
        "검색해서",
        "검색결과",
        "찾아봐",
        "찾아줘",
        "찾아서",
        "확인",
        "확인해",
        "확인해줘",
        "검증해",
        "검증해줘",
        "알려줘",
        "알려주세요",
        "알려",
        "뭐야",
        "무엇",
        "맞아",
        "맞지",
        "웹에서",
        "인터넷에서",
        "온라인에서",
        "출처",
        "제목",
        "제목과",
        "결과",
        "함께",
        "적어줘",
        "적어",
        "보여줘",
        "보여",
        "어떻게",
        "얼마",
        "얼마인지",
        "기준",
        "기준일",
        "날짜",
        "년",
        "월",
        "일",
        "url",
        "링크",
        "주소",
        "current",
        "latest",
        "recent",
        "today",
        "now",
        "search",
        "verify",
        "online",
        "web",
        "tell",
        "me",
        "please",
        "source",
        "title",
        "result",
        "results",
        "date",
    }
)

_COMMUNITY_SUFFIXES = (
    "dcinside.com",
    "fmkorea.com",
    "reddit.com",
    "quora.com",
    "namu.wiki",
)

_COMMUNITY_INTENT_CUES = (
    "반응",
    "후기",
    "경험",
    "사용기",
    "커뮤니티",
    "사람들 생각",
    "사람들 의견",
    "평가 어때",
    "여론",
    "reddit",
    "community",
    "reviews",
    "user experience",
    "what do people think",
)


class SourceTier(str, Enum):
    PRIMARY = "primary"
    TRUSTED_SECONDARY = "trusted_secondary"
    GENERAL = "general"
    COMMUNITY = "community"


@dataclass(frozen=True, slots=True)
class SourceQualityPolicy:
    """Bounded, product-neutral source selection policy.

    Domain hints are caller-owned context. They let a product/task state that a known
    official source (for example a central bank or the product's own documentation) is
    authoritative. A policy built without hints starts from the short
    `DEFAULT_AUTHORITATIVE_DOMAINS` list; a caller that passes its own hints replaces it
    (extend it with `DEFAULT_AUTHORITATIVE_DOMAINS + (...)` to keep it).
    """

    authoritative_domains: tuple[str, ...] = DEFAULT_AUTHORITATIVE_DOMAINS
    trusted_secondary_domains: tuple[str, ...] = ()
    min_relevance_score: float = 0.18
    max_candidates: int | None = MAX_QUALITY_CANDIDATES
    max_selected_sources: int | None = 5

    def __post_init__(self) -> None:
        for name in ("authoritative_domains", "trusted_secondary_domains"):
            raw = getattr(self, name)
            if not isinstance(raw, tuple):
                raw = tuple(raw)
            if len(raw) > MAX_DOMAIN_HINTS:
                raise ValueError(f"{name} exceeds the bounded domain-hint limit")
            normalized = tuple(_normalize_domain_hint(item) for item in raw)
            if len(set(normalized)) != len(normalized):
                raise ValueError(f"{name} must not contain duplicates")
            object.__setattr__(self, name, normalized)
        if set(self.authoritative_domains) & set(self.trusted_secondary_domains):
            raise ValueError("a domain cannot be both authoritative and trusted-secondary")
        if (
            isinstance(self.min_relevance_score, bool)
            or not isinstance(self.min_relevance_score, (int, float))
            or not 0.0 <= float(self.min_relevance_score) <= 1.0
        ):
            raise ValueError("min_relevance_score must be between 0 and 1")
        object.__setattr__(self, "min_relevance_score", float(self.min_relevance_score))
        if self.max_candidates is not None and (
            isinstance(self.max_candidates, bool)
            or not isinstance(self.max_candidates, int)
            or not 1 <= self.max_candidates <= MAX_QUALITY_CANDIDATES
        ):
            raise ValueError(f"max_candidates must be between 1 and {MAX_QUALITY_CANDIDATES}")
        if self.max_selected_sources is not None and (
            isinstance(self.max_selected_sources, bool)
            or not isinstance(self.max_selected_sources, int)
            or not 1 <= self.max_selected_sources <= MAX_SELECTED_SOURCES
        ):
            raise ValueError(f"max_selected_sources must be between 1 and {MAX_SELECTED_SOURCES}")


@dataclass(frozen=True, slots=True)
class SourceQualityAssessment:
    evidence: Evidence
    tier: SourceTier
    relevance_score: float
    authority_score: float
    total_score: float
    reasons: tuple[str, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.evidence, Evidence):
            raise ValueError("evidence must be Evidence")
        if not isinstance(self.tier, SourceTier):
            raise ValueError("tier must be SourceTier")
        for name in ("relevance_score", "authority_score", "total_score"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.0 <= float(value) <= 1.0:
                raise ValueError(f"{name} must be between 0 and 1")
            object.__setattr__(self, name, round(float(value), 6))
        if not isinstance(self.reasons, tuple) or any(not isinstance(item, str) or not item for item in self.reasons):
            raise ValueError("reasons must be a tuple of non-empty strings")

    def to_public_dict(self) -> dict[str, object]:
        return {
            "evidence_id": self.evidence.id,
            "tier": self.tier.value,
            "relevance_score": self.relevance_score,
            "authority_score": self.authority_score,
            "total_score": self.total_score,
            "reasons": list(self.reasons),
        }


@dataclass(frozen=True, slots=True)
class SourceQualitySelection:
    evidence: tuple[Evidence, ...]
    assessments: tuple[SourceQualityAssessment, ...]
    rejected_count: int

    def __post_init__(self) -> None:
        if not isinstance(self.evidence, tuple) or any(not isinstance(item, Evidence) for item in self.evidence):
            raise ValueError("evidence must be a tuple of Evidence")
        if not isinstance(self.assessments, tuple) or any(
            not isinstance(item, SourceQualityAssessment) for item in self.assessments
        ):
            raise ValueError("assessments must be a tuple of SourceQualityAssessment")
        if isinstance(self.rejected_count, bool) or not isinstance(self.rejected_count, int) or self.rejected_count < 0:
            raise ValueError("rejected_count must be a non-negative integer")


def _normalize_domain_hint(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("domain hint must be a string")
    raw = value.strip().lower().rstrip(".")
    if not raw or len(raw) > 253 or "/" in raw or ":" in raw or " " in raw:
        raise ValueError("domain hint must be a plain hostname")
    try:
        normalized = raw.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise ValueError("domain hint is invalid") from exc
    if not re.fullmatch(r"[a-z0-9.-]+", normalized) or normalized.startswith(".") or ".." in normalized:
        raise ValueError("domain hint is invalid")
    return normalized


def _host_for(evidence: Evidence) -> str:
    if not evidence.url:
        return ""
    try:
        normalized = normalize_public_url(evidence.url)
        return (urlsplit(normalized).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def _domain_matches(host: str, hint: str) -> bool:
    return bool(host) and (host == hint or host.endswith("." + hint))


def _is_generic_official_domain(host: str) -> bool:
    if not host:
        return False
    if host.endswith(".go.kr") or host.endswith(".gov"):
        return True
    labels = host.split(".")
    return len(labels) >= 3 and labels[-2] == "gov" and len(labels[-1]) == 2


def _tier_for(host: str, policy: SourceQualityPolicy) -> tuple[SourceTier, str]:
    if any(_domain_matches(host, hint) for hint in policy.authoritative_domains):
        return SourceTier.PRIMARY, "authoritative_domain_hint"
    if _is_generic_official_domain(host):
        return SourceTier.PRIMARY, "official_domain_pattern"
    if any(_domain_matches(host, hint) for hint in policy.trusted_secondary_domains):
        return SourceTier.TRUSTED_SECONDARY, "trusted_secondary_domain_hint"
    if any(_domain_matches(host, suffix) for suffix in _COMMUNITY_SUFFIXES):
        return SourceTier.COMMUNITY, "community_domain"
    return SourceTier.GENERAL, "general_web_domain"


def has_primary_source(
    evidence_items: Sequence[Evidence],
    policy: SourceQualityPolicy | None = None,
) -> bool:
    """Whether any item sits in the primary (official/institutional) tier."""
    resolved_policy = policy or SourceQualityPolicy()
    for item in evidence_items:
        if not isinstance(item, Evidence):
            continue
        tier, _reason = _tier_for(_host_for(item), resolved_policy)
        if tier is SourceTier.PRIMARY:
            return True
    return False


def _tokens(value: str) -> tuple[str, ...]:
    if not isinstance(value, str):
        return ()
    return tuple(match.group(0).casefold() for match in _TOKEN_RE.finditer(value))


def _strip_korean_postposition(token: str) -> str:
    """Remove one trailing Korean postposition from a Hangul token."""

    if not token or not _HANGUL_RE.search(token):
        return token
    for particle in _KOREAN_POSTPOSITIONS:
        if token.endswith(particle) and len(token) - len(particle) >= _MIN_STRIPPED_TOKEN_LEN:
            return token[: -len(particle)]
    return token


def _normalized_tokens(value: str) -> tuple[str, ...]:
    """Script-aware, postposition-aware tokens for both sides of a match.

    Used for the query terms and for the retrieved page text alike, so a
    subject written in either side's spelling reaches the other side.
    """

    if not isinstance(value, str):
        return ()
    result: list[str] = []
    for token in _tokens(value):
        for run in _SCRIPT_RUN_RE.findall(token):
            normalized = _strip_korean_postposition(run)
            if normalized:
                result.append(normalized)
    return tuple(result)


# Navigation intent boilerplate is not topical evidence. Suppress these terms
# only when the query actually requests a website and still has a topical
# entity to match. Never make an unrelated source relevant on a substring.
_NAVIGATION_TOKENS = frozenset({
    "공식", "누리집", "홈페이지", "웹사이트", "사이트", "주소", "링크",
    "official", "website", "homepage", "site", "url",
})
_NAVIGATION_CUES = ("누리집", "홈페이지", "웹사이트", "공식 사이트", "official website", "official site")


def _significant_query_tokens(query: str) -> tuple[str, ...]:
    seen: set[str] = set()
    navigation = any(cue in query.casefold() for cue in _NAVIGATION_CUES)
    originals = _tokens(query)
    normalized = tuple(_normalized_tokens(original) for original in originals)
    topical = (
        tuple(
            token
            for original, tokens in zip(originals, normalized)
            if original not in _NAVIGATION_TOKENS and original not in _QUERY_STOPWORDS
            for token in tokens
            if token not in _NAVIGATION_TOKENS and token not in _QUERY_STOPWORDS and len(token) >= 2
        )
        if navigation else ()
    )
    ignored = _NAVIGATION_TOKENS if navigation and topical else frozenset()
    result: list[str] = []
    for original, tokens in zip(originals, normalized):
        # A fused function word ("웹에서", "인터넷에서") stays one stopword
        # token; it must not leak a subject-like fragment into the query.
        if original in _QUERY_STOPWORDS:
            continue
        for token in tokens:
            if token in _QUERY_STOPWORDS or token in ignored or len(token) < 2 or token in seen:
                continue
            seen.add(token)
            result.append(token)
    if result:
        return tuple(result)
    return tuple(dict.fromkeys(token for token in _tokens(query) if len(token) >= 2))


def _community_intent(query: str) -> bool:
    normalized = query.casefold()
    return any(cue in normalized for cue in _COMMUNITY_INTENT_CUES)


def _relevance(query: str, evidence: Evidence) -> tuple[float, tuple[str, ...]]:
    if evidence.provider in {"mock", "test"}:
        return 1.0, ("synthetic_test_evidence",)

    query_terms = _significant_query_tokens(query)
    if not query_terms:
        return 0.0, ("no_significant_query_terms",)

    title_tokens = set(_normalized_tokens(evidence.title))
    snippet_tokens = set(_normalized_tokens(evidence.snippet))
    host_tokens = set(_normalized_tokens(_host_for(evidence).replace(".", " ")))

    title_matches = tuple(term for term in query_terms if term in title_tokens)
    snippet_matches = tuple(term for term in query_terms if term in snippet_tokens)
    host_matches = tuple(term for term in query_terms if term in host_tokens)
    any_matches = set(title_matches) | set(snippet_matches) | set(host_matches)

    # Exact token matching is intentional: a Korean entity such as `파디엠` must
    # not become relevant merely because a result contains the shorter token `디엠`.
    # Both sides are normalised the same way first (script runs, one trailing
    # Korean postposition), so the comparison stays exact.
    if not any_matches:
        return 0.0, ("no_exact_query_token_match",)

    # Score by the number of distinct query terms that actually match the
    # retrieved source instead of their coverage over the whole query. A long
    # natural-language question carries many non-topical words (dates, source
    # display instructions, answer format requests) that are already filtered
    # above, but any residual ones must not dilute the score of an on-topic
    # result: the denominator no longer grows with the question length.
    title_match_count = len(set(title_matches))
    snippet_match_count = len(set(snippet_matches))
    host_match_count = len(set(host_matches))

    normalized_query = " ".join(query_terms)
    normalized_title = " ".join(_normalized_tokens(evidence.title))
    phrase_bonus = 0.15 if normalized_query and normalized_query in normalized_title else 0.0

    score = min(
        1.0,
        (0.2 * title_match_count)
        + (0.2 * snippet_match_count)
        + (0.05 * host_match_count)
        + phrase_bonus,
    )
    reasons: list[str] = []
    if title_matches:
        reasons.append("query_term_in_title")
    if snippet_matches:
        reasons.append("query_term_in_snippet")
    if host_matches:
        reasons.append("query_term_in_host")
    if phrase_bonus:
        reasons.append("query_phrase_in_title")
    return score, tuple(reasons)


def assess_source_quality(
    query: str,
    evidence: Evidence,
    *,
    decision: SearchDecision | None = None,
    policy: SourceQualityPolicy | None = None,
) -> SourceQualityAssessment:
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must be a non-empty string")
    if not isinstance(evidence, Evidence):
        raise ValueError("evidence must be Evidence")
    resolved_policy = policy or SourceQualityPolicy()
    resolved_decision = decision or decide_search(query)
    if not isinstance(resolved_decision, SearchDecision):
        raise ValueError("decision must be SearchDecision")

    host = _host_for(evidence)
    tier, tier_reason = _tier_for(host, resolved_policy)
    relevance, relevance_reasons = _relevance(query, evidence)
    community_intent = _community_intent(query)

    authority = {
        SourceTier.PRIMARY: 1.0,
        SourceTier.TRUSTED_SECONDARY: 0.78,
        SourceTier.GENERAL: 0.5,
        SourceTier.COMMUNITY: 0.22,
    }[tier]
    if community_intent and tier is SourceTier.COMMUNITY:
        authority = 0.72

    if resolved_decision.disposition is SearchDisposition.MUST_SEARCH:
        relevance_weight, authority_weight = 0.58, 0.42
    elif resolved_decision.disposition is SearchDisposition.SHOULD_SEARCH:
        relevance_weight, authority_weight = 0.66, 0.34
    else:
        relevance_weight, authority_weight = 0.72, 0.28

    total = (relevance * relevance_weight) + (authority * authority_weight)
    reasons = list(relevance_reasons)
    reasons.append(tier_reason)
    if community_intent:
        reasons.append("community_intent")
    return SourceQualityAssessment(
        evidence=evidence,
        tier=tier,
        relevance_score=relevance,
        authority_score=authority,
        total_score=min(1.0, total),
        reasons=tuple(reasons),
    )


def select_grounding_evidence(
    query: str,
    evidence_items: Sequence[Evidence],
    *,
    decision: SearchDecision | None = None,
    policy: SourceQualityPolicy | None = None,
    limit: int | None = None,
) -> SourceQualitySelection:
    """Filter, deduplicate and rank evidence for model grounding.

    Provider order is never trusted as truth authority. A rejected result is only
    considered unsuitable for this query/context; the function does not assert
    that the underlying page is false.
    """

    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must be a non-empty string")
    resolved_policy = policy or SourceQualityPolicy()
    resolved_decision = decision or decide_search(query)
    resolved_limit = resolved_policy.max_selected_sources if limit is None else limit
    if resolved_limit is not None and (
        isinstance(resolved_limit, bool)
        or not isinstance(resolved_limit, int)
        or resolved_limit < 1
        or (
            resolved_policy.max_selected_sources is not None
            and resolved_limit > MAX_SELECTED_SOURCES
        )
    ):
        raise ValueError(f"limit must be between 1 and {MAX_SELECTED_SOURCES}")

    unique: list[Evidence] = []
    seen_urls: set[str] = set()
    considered = 0
    for item in evidence_items:
        if resolved_policy.max_candidates is not None and considered >= resolved_policy.max_candidates:
            break
        if not isinstance(item, Evidence):
            continue
        considered += 1
        if not item.url:
            continue
        try:
            canonical = normalize_public_url(item.url)
        except ValueError:
            continue
        if canonical in seen_urls:
            continue
        seen_urls.add(canonical)
        unique.append(item)

    assessments = [
        assess_source_quality(
            query,
            item,
            decision=resolved_decision,
            policy=resolved_policy,
        )
        for item in unique
    ]
    accepted = [
        item
        for item in assessments
        if item.relevance_score >= resolved_policy.min_relevance_score
    ]
    # #9672: when the question must be answered from evidence, an official
    # source leads even over a more relevant general one; the blended score
    # alone let an exact-title blog outrank the institution.
    if resolved_decision.disposition is SearchDisposition.MUST_SEARCH:
        tier_order = {
            SourceTier.PRIMARY: 0,
            SourceTier.TRUSTED_SECONDARY: 1,
            SourceTier.GENERAL: 2,
            SourceTier.COMMUNITY: 3,
        }
        accepted.sort(
            key=lambda item: (
                tier_order[item.tier],
                -item.total_score,
                -item.relevance_score,
                item.evidence.url or "",
                item.evidence.id,
            )
        )
    else:
        accepted.sort(
            key=lambda item: (
                -item.total_score,
                -item.relevance_score,
                item.evidence.url or "",
                item.evidence.id,
            )
        )
    selected_assessments = tuple(accepted if resolved_limit is None else accepted[:resolved_limit])
    return SourceQualitySelection(
        evidence=tuple(item.evidence for item in selected_assessments),
        assessments=selected_assessments,
        rejected_count=max(0, len(unique) - len(selected_assessments)),
    )