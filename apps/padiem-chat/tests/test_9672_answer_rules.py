"""#9672: the answer-style rules reach the request that is really assembled for a Chat turn.

No model is called: the B14 side is an in-memory transport that records the request body, and the
web provider is a recording fake. Every assertion reads the assembled system message, never a source file.
"""
from __future__ import annotations

import json

import httpx
import pytest

from app.auto_grounding import AutoGroundingService
from app.chat_search_dates import dated_search_query
from app.config import Settings
from app.evidence import Evidence
from app.grounding import GroundedChatService
from app.main import create_app
import app.model_policy as model_policy_module
from app.model_policy import DEFAULT_B14_MODEL_ID
from padiem_ai_core.dispatch_preinstruction import ANSWER_STYLE_RULES, PREINSTRUCTION_VERSION
from padiem_ai_core.grounding_runtime import GROUNDING_SOURCE_LIST_RULE

CURRENT = [{"role": "user", "content": "오늘 공개된 AI 정책을 찾아서 알려줘"}]
STABLE = [{"role": "user", "content": "중력의 원리를 쉽게 설명해줘"}]
# The owner asked for the added wording to stay short: every dispatch carries it.
ADDED_CHARS_BUDGET = 600


@pytest.fixture(autouse=True)
def _signed_in_chat(monkeypatch):
    from app import chat_routes

    monkeypatch.setattr(chat_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(chat_routes, "current_user_id", lambda request: "usr_" + "7" * 32)


@pytest.fixture(autouse=True)
def _selected_model(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        model_policy_module, "EXECUTABLE_B14_MODEL_IDS", frozenset({DEFAULT_B14_MODEL_ID})
    )


class RecordingProvider:
    def __init__(self):
        self.search_calls: list[str] = []

    async def search(self, query: str, limit: int = 5):
        self.search_calls.append(query)
        return [
            Evidence(
                id=f"auto_{index}",
                title=f"Verified source {index}",
                url=f"https://example.com/source/{index}",
                snippet=f"Verified current fact {index}",
                retrieved_at="2026-09-01T00:00:00Z",
                provider="test",
                source_type="search",
            )
            for index in range(1, limit + 1)
        ]

    async def fetch(self, url: str):
        raise AssertionError("an automatic simple search must not fetch pages")


def _answer() -> dict:
    return {
        "choices": [{"message": {"role": "assistant", "content": "답변입니다."}}],
        "business14": {
            "request_id": "b14req_9672",
            "route_mode": "manual",
            "selected_model": DEFAULT_B14_MODEL_ID,
            "selected_provider": "Poolside",
        },
    }


async def _assembled_system(messages: list[dict]) -> tuple[str, RecordingProvider]:
    """Post one Chat turn and return the system message the model side would have received."""
    seen: list[dict] = []

    async def b14_handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=_answer())

    app = create_app(
        Settings(runtime_mode="b14", b14_base_url="https://b14.example", web_provider="mock"),
        transport=httpx.MockTransport(b14_handler),
    )
    provider = RecordingProvider()
    app.state.web_provider = provider
    app.state.grounded_chat = GroundedChatService(app.state.b14_client, provider)
    app.state.auto_grounding = AutoGroundingService(provider)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/chat", json={"messages": messages})
    assert response.status_code == 200
    assert len(seen) == 1, "the in-memory transport must be the only responder"
    system = [m["content"] for m in seen[0]["messages"] if m["role"] == "system"]
    assert len(system) == 1
    return system[0], provider


@pytest.mark.asyncio
async def test_plain_turn_carries_every_style_rule_inside_the_response_policy() -> None:
    system, provider = await _assembled_system(STABLE)

    assert provider.search_calls == []
    assert PREINSTRUCTION_VERSION in system
    policy_start = system.index("응답 규칙:")
    identity_start = system.index("모델 이름")
    positions = []
    for rule in ANSWER_STYLE_RULES:
        positions.append(system.index(rule))
        # Wherever the response policy is carried, all four rules travel with it.
        assert system.count(rule) == system.count(PREINSTRUCTION_VERSION)
    # The rules sit between the existing language rule and the identity rules, in the owner's order.
    assert policy_start < positions[0] < positions[1] < positions[2] < positions[3] < identity_start
    # A turn without a web search carries no source-list rule: it has no source list to forbid.
    assert GROUNDING_SOURCE_LIST_RULE not in system
    assert "웹 근거 사용 규칙" not in system


@pytest.mark.asyncio
async def test_mail_draft_uses_the_same_style_rules_without_grounding() -> None:
    system, provider = await _assembled_system([
        {"role": "user", "content": "거래처 담당자 님께 볼 연말 감사 인사 메일 초안 써줘"},
    ])

    assert provider.search_calls == []
    assert ANSWER_STYLE_RULES[1] in system  # #9650: no stray English in Korean answers.
    assert ANSWER_STYLE_RULES[3] in system  # #9651: concise, natural, non-repetitive mail.
    assert "웹 근거 사용 규칙" not in system
    assert GROUNDING_SOURCE_LIST_RULE not in system


@pytest.mark.asyncio
async def test_each_rule_names_the_behaviour_it_is_for() -> None:
    system, _ = await _assembled_system(STABLE)

    policy_copies = system.count(PREINSTRUCTION_VERSION)
    assert policy_copies >= 1
    for marker in ("표 한 장", "영어 단어", "제공된 근거에 따르면", "사과는 한 번만"):
        assert system.count(marker) == policy_copies, marker


@pytest.mark.asyncio
async def test_searched_turn_adds_the_source_list_rule_once_after_the_style_rules() -> None:
    system, provider = await _assembled_system(CURRENT)

    assert provider.search_calls == [dated_search_query(CURRENT[0]["content"])[0]]
    assert system.count(GROUNDING_SOURCE_LIST_RULE) == 1
    assert system.index(ANSWER_STYLE_RULES[-1]) < system.index("웹 근거 사용 규칙")
    # The citation numbers the screen links to are still asked for.
    assert "[1], [2]처럼 출처 번호를 붙이세요" in system


def test_added_wording_stays_within_the_character_budget() -> None:
    added = sum(len(rule) for rule in ANSWER_STYLE_RULES) + len(GROUNDING_SOURCE_LIST_RULE)
    assert added <= ADDED_CHARS_BUDGET, added
