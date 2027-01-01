"""Chat's default-turn B14 stream bodies are the shared B14 contract fixture.

2026-12-17: a default Chat turn (no model chosen) reaches B14 with no ``model``
and ``business14.product_tier`` (#10002). B14's streaming lane refused every
such turn on COM2 while both sides' own unit tests passed, because no test fed
the body Chat really sends into B14's real request handling.

The fixture ``chat_default_turn_stream_bodies.json`` (kept beside B14's tests)
is that body for every grade, administrator included, plus the three tool turns
Chat really sends: the PC read set, the PC set with the write tool and a forced
tool call, and the connector read set. Each tool turn is built with Chat's own
tool builders, not typed in. Only the system message text, which carries the
server clock, is a placeholder.

B14's ``test_chat_default_turn_stream_contract.py`` runs the fixture through
the real streaming endpoint inside a COM2-shaped request scope. This test proves
Chat still sends exactly it: the real ``B14Client.stream_text_auto`` captured at
the HTTP transport. Change either side and one of the two fails; both run in the
service-contract workflow.

To record a deliberate change, run this file with
``PADIEM_WRITE_CHAT_B14_CONTRACT=1`` and review the fixture diff.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import httpx
import pytest

from app.b14_client import B14Client
from app.chat_connector_tools import ConnectorToolGrant, _tools_for_decision
from app.chat_pc_drive import pc_task_intent
from app.config import Settings
from app.model_first import pc_tools_for_context
from app.model_policy import request_tier_context
from padiem_ai_core.b14_streaming import B14_STREAM_PREVIEW_PATH
from padiem_ai_core.conversation_bounds import (
    ConversationTurnOptions,
    conversation_turn_scope,
)

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "apps/korean-ai-platform/tests/fixtures/chat_default_turn_stream_bodies.json"
PLACEHOLDER = "<chat-system-instruction>"
GRADES = ("free", "plus", "pro", "max", "admin")
TOOL_GRADES = ("free", "max", "admin")
MESSAGES = [{"role": "user", "content": "안녕하세요"}]

PC_READ_SCOPES = ["query_drives", "files_list", "files", "browser"]
#: scenario -> (user text, PC scopes the verified PC allows, or None for the
#: connector set). The tools and the tool choice come from Chat's own code.
TOOL_SCENARIOS = {
    "pc_read_auto": ("내 PC에 어떤 드라이브가 있는지 알려줘", [*PC_READ_SCOPES, "files_write"]),
    "pc_write_required": (
        "내 PC D 드라이브의 메모.txt 파일에 오늘 할 일을 저장해 줘",
        PC_READ_SCOPES + ["files_write"],
    ),
    "connector_read": ("이번 주 일정과 최근 메일을 확인해 줘", None),
}
EXPECTED_TOOL_NAMES = {
    "pc_read_auto": ["query_drives", "files_list", "files", "browser", "files_write"],
    "pc_write_required": ["query_drives", "files_list", "files", "browser", "files_write"],
    "connector_read": [
        "drive_read", "calendar_read", "gmail_search", "gmail_read",
        "gmail_create_draft", "gmail_delete_draft",
    ],
}
EXPECTED_TOOL_CHOICE = {
    "pc_read_auto": "auto", "pc_write_required": "required", "connector_read": "auto",
}


class _Chunks(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk

    async def aclose(self) -> None:
        pass


def _frame() -> bytes:
    payload = {
        "id": "contract", "object": "chat.completion.chunk", "model": "contract",
        "choices": [{"index": 0, "delta": {"content": "OK"}, "finish_reason": None}],
        "business14": {
            "request_id": "contract", "route_mode": "manual",
            "selected_model": "contract", "selected_route_id": "platform:contract",
            "fallback_used": False, "attempt_count": 1,
        },
    }
    return b"data: " + json.dumps(payload).encode("utf-8") + b"\n\n"


def _capture(
    grade: str, *, messages=MESSAGES, tools=(), tool_choice=None, model_override=False,
) -> dict:
    seen: dict = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"},
            stream=_Chunks([_frame(), b"data: [DONE]\n\n"]),
        )

    client = B14Client(
        Settings(runtime_mode="b14", b14_base_url="https://b14.internal"),
        stream_transport=httpx.MockTransport(handler),
        require_service_binding=True,
    )
    turn = ConversationTurnOptions.parse({
        "grade": grade, "administrator": grade == "admin", "text_length": 5,
        "depth": None, "input_chars": None, "model_override": model_override,
    })
    extra = {"tools": tools, "tool_choice": tool_choice} if tools else {}

    async def consume() -> None:
        # The grade's default model is what Chat's policy resolves; a default
        # turn still leaves it off the wire so B14 follows its own order.
        with conversation_turn_scope(turn), request_tier_context(
            grade, model_id=f"synthetic/{grade}-default",
        ):
            events = [event async for event in client.stream_text_auto(messages, **extra)]
        assert events and events[-1].done is True

    asyncio.run(consume())
    return seen


def _normalized(seen: dict) -> dict:
    copy = {"path": seen["path"], "body": json.loads(json.dumps(seen["body"]))}
    assert copy["body"]["messages"][0]["role"] == "system"
    copy["body"]["messages"][0]["content"] = PLACEHOLDER
    return copy


def _scenario_request(name: str) -> tuple[list[dict], tuple, str]:
    """The messages, tools and tool choice Chat's own code builds for one scenario."""
    text, scopes = TOOL_SCENARIOS[name]
    messages = [{"role": "user", "content": text}]
    if scopes is None:
        tools = _tools_for_decision(
            ConnectorToolGrant(reason="granted", drive=True, calendar=True, gmail=True)
        )
        return messages, tools, "auto"
    tools = pc_tools_for_context({"pc_tools": {"allowed_scopes": scopes}}, text)
    # orchestration_routes presses for a call only on a clear PC task.
    choice = "required" if tools and pc_task_intent(text, requested_device=False) else "auto"
    return messages, tools, choice


def _build_turns() -> dict:
    return {grade: _normalized(_capture(grade)) for grade in GRADES}


def _build_tool_turns() -> dict:
    out: dict = {}
    for name in TOOL_SCENARIOS:
        messages, tools, choice = _scenario_request(name)
        out[name] = {
            grade: _normalized(
                _capture(grade, messages=messages, tools=tools, tool_choice=choice)
            )
            for grade in TOOL_GRADES
        }
    return out


def _document() -> dict:
    return {
        "_about": [
            "Contract fixture: the exact body Padiem Chat sends to the B14 streaming endpoint,",
            "captured from Chat's real B14Client.stream_text_auto through an HTTP mock transport.",
            "turns: a default turn (no model chosen), one per grade, administrator included.",
            "tool_turns: the tool turns Chat really sends (PC read set, PC set with the write tool",
            "and a forced call, connector read set); tools and tool choice come from Chat's own builders.",
            "Only the system message text is replaced by the placeholder below (it carries the server clock).",
            "apps/padiem-chat/tests/test_chat_b14_default_turn_wire_contract.py proves Chat still sends",
            "exactly these bodies; apps/korean-ai-platform/tests/test_chat_default_turn_stream_contract.py",
            "feeds them to B14's real streaming endpoint inside a COM2-shaped request scope.",
            "Regenerate: PADIEM_WRITE_CHAT_B14_CONTRACT=1 pytest this Chat test, then review the diff.",
        ],
        "system_content_placeholder": PLACEHOLDER,
        "turns": _build_turns(),
        "tool_turns": _build_tool_turns(),
    }


@pytest.mark.skipif(
    os.environ.get("PADIEM_WRITE_CHAT_B14_CONTRACT") != "1",
    reason="records the fixture only when asked",
)
def test_record_the_contract_fixture():
    FIXTURE.write_text(
        json.dumps(_document(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
    )


CONTRACT = json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_the_contract_covers_every_grade_and_the_three_tool_turns():
    assert CONTRACT["system_content_placeholder"] == PLACEHOLDER
    assert set(CONTRACT["turns"]) == set(GRADES)
    assert set(CONTRACT["tool_turns"]) == set(TOOL_SCENARIOS)
    for name, by_grade in CONTRACT["tool_turns"].items():
        assert set(by_grade) == set(TOOL_GRADES), name


@pytest.mark.parametrize("grade", GRADES)
def test_chat_default_turn_body_is_the_b14_contract_fixture(grade):
    sent = _normalized(_capture(grade))
    assert sent["path"] == B14_STREAM_PREVIEW_PATH
    assert "model" not in sent["body"]
    assert sent["body"]["business14"]["product_tier"] == grade
    # Any change to what Chat sends must be made in the shared fixture too,
    # which runs B14's contract test against the new body.
    assert sent == CONTRACT["turns"][grade]


@pytest.mark.parametrize("grade", TOOL_GRADES)
@pytest.mark.parametrize("scenario", sorted(TOOL_SCENARIOS))
def test_chat_tool_turn_body_is_the_b14_contract_fixture(scenario, grade):
    messages, tools, choice = _scenario_request(scenario)
    # The scenario really offers what its name says, so the fixture cannot
    # drift into a body without tools.
    assert [tool.name for tool in tools] == EXPECTED_TOOL_NAMES[scenario]
    assert choice == EXPECTED_TOOL_CHOICE[scenario]
    sent = _normalized(_capture(grade, messages=messages, tools=tools, tool_choice=choice))
    assert sent["path"] == B14_STREAM_PREVIEW_PATH
    assert "model" not in sent["body"]
    assert sent["body"]["business14"]["product_tier"] == grade
    assert [item["function"]["name"] for item in sent["body"]["tools"]] == (
        EXPECTED_TOOL_NAMES[scenario]
    )
    assert sent["body"]["tool_choice"] == EXPECTED_TOOL_CHOICE[scenario]
    assert sent == CONTRACT["tool_turns"][scenario][grade]


@pytest.mark.parametrize("grade", ("free", "admin"))
def test_a_user_chosen_model_is_still_named_with_its_grade(grade):
    body = _capture(grade, model_override=True)["body"]
    assert body["model"] == f"synthetic/{grade}-default"
    assert body["business14"]["product_tier"] == grade
