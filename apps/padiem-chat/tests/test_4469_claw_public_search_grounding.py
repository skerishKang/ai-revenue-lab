"""#4469: Claw asks a model to decide on web search, then grounds through the Engine.

The judgement is the model's. This lane's job is to keep private material from leaving,
to reuse the existing Engine operations instead of a second search path, to tie a claim to
verifiable provenance, and to hand the answer to the model the user already selected.
"""
from __future__ import annotations


import pytest

from app.claw_search_decision import (
    ClawSearchOutcome,
    build_judgement_digest,
    is_private,
    normalize_judged_query,
    verdict_from_model,
)

FENCED = "웹 근거 사용 규칙:\n[1] {\"title\": \"공고\", \"snippet\": \"2026년 신청 기간\"}"


def turns(*pairs):
    return [{"role": role, "content": content} for role, content in pairs]


# --- the model, not a keyword list, decides ---------------------------------


# --- reuse of the existing engine, not a second search path ------------------


# --- provenance and the untrusted-content fence ------------------------------


# --- decision helpers --------------------------------------------------------


def test_digest_is_bounded_by_a_literal_ceiling_not_by_its_own_constant():
    digest = build_judgement_digest(turns(*[("user", f"질문 {i} " + "긴" * 500) for i in range(40)]))
    assert digest is not None
    assert len(digest) <= 3_000, "the ceiling is a contract, not a constant to re-read"
    assert digest.count("질문 39") == 1 and "질문 0" not in digest, "only the recent window travels"
    assert build_judgement_digest([]) is None
    assert build_judgement_digest("") is None
    assert build_judgement_digest(None) is None


@pytest.mark.parametrize("text", [
    "담당자 kim@company.co.kr 정책 최신 현황",
    "고객 010-1234-5678 현황",
    "첨부 sample.xlsx 기준 가격",
    "bearer abc123 토큰 정책",
])
def test_private_shapes_are_refused_as_queries(text):
    assert is_private(text)
    assert normalize_judged_query(text) is None


def test_unparseable_or_missing_verdicts_fail_closed():
    for raw in (None, "yes", {}, {"needs_search": "true"}, {"needs_search": True}):
        verdict = verdict_from_model(raw)
        assert verdict.outcome in {ClawSearchOutcome.NO_SEARCH, ClawSearchOutcome.CLARIFY}
        assert not verdict.should_search


def test_verdict_mapping_covers_the_three_outcomes():
    assert verdict_from_model({"needs_search": False, "reason": "stable_knowledge"}).outcome is ClawSearchOutcome.NO_SEARCH
    assert verdict_from_model({"needs_search": False, "reason": "clarify_context"}).outcome is ClawSearchOutcome.CLARIFY
    assert verdict_from_model({"needs_search": True, "query": "공고", "reason": "fresh_public_fact"}).should_search


# --- answer surface and dispatch identity ------------------------------------


def test_grounding_is_an_additive_optional_on_the_existing_p01_request_seam():
    import inspect

    from kagent.p01_adapter import P01CoreOrchestrationAdapter, P01RequestFactory

    for target in (P01RequestFactory.build, P01CoreOrchestrationAdapter.execute):
        assert inspect.signature(target).parameters["additional_system_context"].default is None


def test_grounding_reaches_the_request_without_changing_the_selected_model():
    from kagent.p01_adapter import P01RequestFactory
    from kagent.p01_run_flow import create_claw_run

    def build(**kwargs):
        return P01RequestFactory().build(
            create_claw_run("padiem-chat", "public news question", model_only_text=True), **kwargs
        )

    ungrounded = build()
    grounded = build(additional_system_context=FENCED)
    assert ungrounded.execution_request.additional_system_context is None
    assert grounded.execution_request.additional_system_context == FENCED
    assert dict(grounded.execution_request.agent.model_policy) == dict(
        ungrounded.execution_request.agent.model_policy
    ), "grounding must not select, reroute or add an answer model"
    assert grounded.execution_request.messages == ungrounded.execution_request.messages


# --- review fix 1: the judge reads owner-verified history, not browser turns --


def test_digest_window_is_bounded_for_a_long_verified_context():
    digest = build_judgement_digest("앞선 대화 " + "긴 이력 " * 2_000 + " 현재 요청: 올해도 되니?")
    assert digest is not None and len(digest) <= 3_000
    assert digest.endswith("현재 요청: 올해도 되니?"), "the current question must survive the window"


# --- review fix 2: a refused request is refused before any judgement --------
