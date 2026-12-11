"""#9655 stage 2: the card-capability declaration adds the mail-card guide once.

The screen sends ``a2ui_cards: true`` by default (``?a2ui=off`` and the
server env switch turn it off). Without the declaration the composed system
context is byte-identical to before; with it, the shared mail-card guide
joins exactly once and nothing else changes. No model is called: the B14 side is an in-memory
transport that records the request, and every assertion reads the system
message it received (the #9672 harness, with the dispatch clock pinned so
the character-for-character comparison is meaningful).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
import pytest

from app.auto_grounding import AutoGroundingService
from app.config import Settings
from app.evidence import Evidence
from app.grounding import GroundedChatService
from app.main import create_app
import app.model_policy as model_policy_module
from app.model_policy import DEFAULT_B14_MODEL_ID
from app.request_contract import (
    BrowserRequestError,
    _validate_payload_parts,
    declared_a2ui_cards,
)
from padiem_ai_core.dispatch_preinstruction import (
    MAIL_CARD_GUIDE,
    PREINSTRUCTION_VERSION,
    render_dispatch_preinstruction,
)

STABLE = [{"role": "user", "content": "중력의 원리를 쉽게 설명해줘"}]
MAIL_DRAFT = [{"role": "user", "content": "김민수 팀장님께 보낼 답장 초안을 써 줘"}]
SAMPLE = datetime(2026, 10, 12, 15, 0, 0, tzinfo=timezone.utc)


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


class _Provider:
    async def search(self, query: str, limit: int = 5):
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


def _answer_payload() -> dict:
    return {
        "choices": [{"message": {"role": "assistant", "content": "답변입니다."}}],
        "business14": {
            "request_id": "b14req_9655s2",
            "route_mode": "manual",
            "selected_model": DEFAULT_B14_MODEL_ID,
            "selected_provider": "Poolside",
        },
    }


async def _chat_turn_systems(messages: list[dict], **extra) -> list[str]:
    seen: list[dict] = []

    async def b14_handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=_answer_payload())

    app = create_app(
        Settings(runtime_mode="b14", b14_base_url="https://b14.example", web_provider="mock"),
        transport=httpx.MockTransport(b14_handler),
    )
    # Pin the dispatch clock: the comparison below is character-for-character.
    app.state.b14_client._dispatch_wall_clock = lambda: SAMPLE
    provider = _Provider()
    app.state.web_provider = provider
    app.state.grounded_chat = GroundedChatService(app.state.b14_client, provider)
    app.state.auto_grounding = AutoGroundingService(provider)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/chat", json={"messages": messages, **extra})
    assert response.status_code == 200, response.text
    assert seen, "the in-memory transport must be the only responder"
    systems: list[str] = []
    for payload in seen:
        system = [m["content"] for m in payload["messages"] if m["role"] == "system"]
        assert len(system) == 1
        systems.append(system[0])
    return systems


@pytest.mark.asyncio
async def test_without_the_card_flag_the_context_is_byte_identical_and_guideless() -> None:
    first = (await _chat_turn_systems(STABLE))[0]
    second = (await _chat_turn_systems(STABLE))[0]

    assert first == second
    assert first.count(PREINSTRUCTION_VERSION) == 1
    assert MAIL_CARD_GUIDE not in first
    assert "카드 안내:" not in first


@pytest.mark.asyncio
async def test_with_the_card_flag_the_guide_joins_once_and_nothing_else_changes() -> None:
    off = (await _chat_turn_systems(STABLE))[0]
    on = (await _chat_turn_systems(STABLE, a2ui_cards=True))[0]

    assert on.count(MAIL_CARD_GUIDE) == 1
    assert on == off + "\n\n" + MAIL_CARD_GUIDE


@pytest.mark.asyncio
async def test_a_mail_draft_turn_with_the_flag_carries_the_guide_once() -> None:
    systems = await _chat_turn_systems(MAIL_DRAFT, a2ui_cards=True)

    assert all(system.count(MAIL_CARD_GUIDE) <= 1 for system in systems)
    assert any(system.count(MAIL_CARD_GUIDE) == 1 for system in systems)


def test_declared_cards_follow_the_server_env_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PADIEM_CHAT_A2UI_CARDS_ENABLED", raising=False)
    assert declared_a2ui_cards({"a2ui_cards": True}) is True
    monkeypatch.setenv("PADIEM_CHAT_A2UI_CARDS_ENABLED", "false")
    assert declared_a2ui_cards({"a2ui_cards": True}) is False


@pytest.mark.asyncio
async def test_the_server_env_switch_off_drops_the_guide_even_when_declared(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PADIEM_CHAT_A2UI_CARDS_ENABLED", "false")
    systems = await _chat_turn_systems(MAIL_DRAFT, a2ui_cards=True)

    assert systems
    assert all(MAIL_CARD_GUIDE not in system for system in systems)


def test_the_guide_forbids_a_card_block_for_non_mail_questions() -> None:
    assert "그 밖의 질문에는 a2ui 블록을 쓰지 마세요" in MAIL_CARD_GUIDE


def test_the_preinstruction_render_alone_never_contains_the_guide() -> None:
    rendered = render_dispatch_preinstruction(SAMPLE)

    assert MAIL_CARD_GUIDE not in rendered
    assert "카드 안내:" not in rendered


def test_the_card_flag_must_be_exactly_true() -> None:
    messages = [{"role": "user", "content": "메일 초안을 써 줘"}]
    _validate_payload_parts({"messages": messages})
    _validate_payload_parts({"messages": messages, "a2ui_cards": True})
    assert declared_a2ui_cards({"a2ui_cards": True}) is True
    assert declared_a2ui_cards({}) is False
    assert declared_a2ui_cards({"a2ui_cards": "on"}) is False
    for bad in ("on", "true", 1, False, None):
        with pytest.raises(BrowserRequestError) as caught:
            _validate_payload_parts({"messages": messages, "a2ui_cards": bad})
        assert caught.value.reason == "a2ui_cards_invalid"


def test_the_guide_template_is_the_stage1_mail_card_shape() -> None:
    block = MAIL_CARD_GUIDE.split("```a2ui\n", 1)[1].rsplit("\n```", 1)[0]
    message = json.loads(block)
    surface = message["createSurface"]

    assert message["version"] == "1.0"
    assert surface["catalogId"] == "padiem-chat-v1"
    assert set(surface["dataModel"]["mail"]) == {"to", "subject", "body"}
    by_id = {component["id"]: component for component in surface["components"]}
    assert by_id["mail_button"]["child"] == "mail_label"
    assert by_id["mail_label"]["text"] == "메일로 보내기"
    assert by_id["mail_button"]["action"]["functionCall"] == {
        "@call": "openMail",
        "args": {
            "to": {"@path": "/mail/to"},
            "subject": {"@path": "/mail/subject"},
            "body": {"@path": "/mail/body"},
        },
    }
    assert by_id["copy_button"]["action"]["functionCall"]["args"] == {"target": "mail"}
