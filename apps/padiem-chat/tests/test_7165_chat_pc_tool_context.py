"""#7165: the Chat system context follows the tools offered and the verified PC.

The model used to answer "PADIEM is a remote AI, it cannot reach your computer"
even on a turn where the owner's PC was connected. The sentence now follows the
turn's own tool tuple AND the server-verified connection state: tools present ->
the connected PC is described as usable; connected but no tool on this turn ->
say the PC is connected and only this turn's range is missing; no verified PC ->
guide the connection. No branch invents a "remote AI" limit.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

import app.chat_pc_drive as pc_lane

from starlette.testclient import TestClient

from app.auth import SESSION_COOKIE, create_session_token
from app.chat_pc_drive import CHAT_PC_TOOL_DEFINITIONS
from app.chat_pc_note import (
    PC_TOOLS_ABSENT_NOTE,
    PC_TOOLS_CONNECTED_NOTE,
    PC_TOOLS_PRESENT_NOTE,
    PC_TOOLS_MODEL_NOTE,
    PC_TOOLS_EXCLUDED_MODEL_NOTE,
    PC_TOOLS_SELECTION_NOTE,
    PC_TOOLS_PROJECT_NOTE,
    pc_turn_note,
)

from test_5574_frontend_pc_route_harness import (
    CHROME_5574_TEXT,
    DEVICE_ID,
    OWNER,
    _AnsweringB14,
    _PcHarness,
)

BASE = "https://chat.example-5574.test"


def _stream_context(
    *,
    tools_declared: bool,
    text: str = CHROME_5574_TEXT,
    device_rows=None,
    mesh_rows=None,
    saved_device=DEVICE_ID,
) -> str:
    harness = _PcHarness(
        tools_declared=tools_declared, b14=_AnsweringB14(),
        device_rows=device_rows, mesh_rows=mesh_rows, saved_device=saved_device,
    )
    asyncio.run(harness.seed_identity())
    app, config = harness.create_app(orchestration=False)
    with TestClient(app, base_url=BASE) as client:
        client.cookies.set(

            SESSION_COOKIE, create_session_token(config, OWNER, canonical_session_id=next(iter(harness.authority.sessions.values())).session_id),

            domain="chat.example-5574.test", path="/",
        )
        response = client.post(
            "/api/chat/stream",
            json={"messages": [{"role": "user", "content": text}]},
        )
        assert response.status_code == 200, response.text
    assert len(harness.b14.calls) == 1, harness.b14.calls
    return harness.b14.calls[0]["additional_system_context"] or ""


def test_a_turn_with_pc_tools_describes_the_connected_pc_as_usable() -> None:
    context = _stream_context(tools_declared=True)
    assert PC_TOOLS_PRESENT_NOTE in context
    assert PC_TOOLS_ABSENT_NOTE not in context
    # The old wrong answer is named and forbidden, not left to the model.
    assert "원격 AI" in context


def test_a_connected_pc_turn_without_tools_is_not_described_as_disconnected() -> None:
    context = _stream_context(tools_declared=False)
    assert PC_TOOLS_MODEL_NOTE in context
    assert PC_TOOLS_ABSENT_NOTE not in context
    assert "다시 로그인" not in context


def test_a_turn_without_any_verified_pc_guides_the_connection() -> None:
    context = _stream_context(
        tools_declared=True, device_rows=[], mesh_rows=[], saved_device=None,
    )
    assert PC_TOOLS_ABSENT_NOTE in context
    assert PC_TOOLS_CONNECTED_NOTE not in context
    assert "연결하는 방법" in context


def test_the_note_is_chosen_by_the_offered_tools_not_by_fixed_text() -> None:
    assert pc_turn_note(CHAT_PC_TOOL_DEFINITIONS) == PC_TOOLS_PRESENT_NOTE
    assert pc_turn_note(()) == PC_TOOLS_ABSENT_NOTE
    assert pc_turn_note((), pc_connected=True) == PC_TOOLS_CONNECTED_NOTE



@pytest.mark.parametrize("reason,expected", [
    ("project_turn", PC_TOOLS_PROJECT_NOTE),
    ("model_without_tools", PC_TOOLS_MODEL_NOTE),
    ("model_excluded", PC_TOOLS_EXCLUDED_MODEL_NOTE),
    ("selected_device_unconfirmed", PC_TOOLS_SELECTION_NOTE),
])
def test_server_reason_has_one_fixed_note_without_connection_invention(reason, expected):
    assert pc_turn_note((), pc_connected=True, reason=reason) == expected
    assert "Claw를 다시" not in expected
    assert "로그인하" not in expected


def test_unverified_pc_alone_gets_connection_guidance():
    assert pc_turn_note((), reason="pc_not_verified") == PC_TOOLS_ABSENT_NOTE


@pytest.mark.parametrize("reason", [
    "project_turn", "model_without_tools", "model_excluded",
    "selected_device_unconfirmed", "pc_not_verified",
])
def test_offered_tools_keep_the_original_note(reason):
    assert pc_turn_note(CHAT_PC_TOOL_DEFINITIONS, reason=reason) == PC_TOOLS_PRESENT_NOTE


def test_model_exclusion_is_checked_before_pc_authority(monkeypatch):
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    async def should_not_check(*args, **kwargs):
        raise AssertionError("excluded route must not touch PC")
    monkeypatch.setattr(pc_lane, "chat_pc_tools_available", should_not_check)
    result = asyncio.run(pc_lane.pc_tool_entry_exclusion_reason(
        request, uid="owner", model_id="google/gemma-test",
    ))
    assert result == "model_excluded"


def test_model_without_tools_does_not_claim_disconnected_pc(monkeypatch):
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    async def no_native_tools(*args, **kwargs):
        return False
    async def should_not_check(*args, **kwargs):
        raise AssertionError("route without tools must not read PC grants")
    monkeypatch.setattr(pc_lane, "chat_pc_route_declares_tools", no_native_tools)
    monkeypatch.setattr(pc_lane, "chat_pc_tools_available", should_not_check)
    result = asyncio.run(pc_lane.pc_tool_entry_exclusion_reason(
        request, uid="owner", model_id="tool-less-model",
    ))
    assert result == "model_without_tools"


def test_selected_device_mismatch_is_distinct_from_missing_pc(monkeypatch):
    from app import pc_work_context
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    async def yes(*args, **kwargs):
        return True
    async def no(*args, **kwargs):
        return False
    async def owner(*args, **kwargs):
        return SimpleNamespace(session_id="session"), "owner", "workspace"
    async def selection(*args, **kwargs):
        return SimpleNamespace(status=pc_work_context.SAVED_SELECTION_SELECTED, device_id="node")
    async def context(*args, **kwargs):
        return SimpleNamespace(tool_available=True, selected_confirmed=False)
    monkeypatch.setattr(pc_lane, "chat_pc_route_declares_tools", yes)
    monkeypatch.setattr(pc_lane, "chat_pc_tools_available", no)
    monkeypatch.setattr(pc_lane, "_resolve_chat_owner", owner)
    monkeypatch.setattr(pc_work_context, "read_saved_device_selection", selection)
    monkeypatch.setattr(pc_work_context, "resolve_pc_work_context", context)
    result = asyncio.run(pc_lane.pc_tool_entry_exclusion_reason(
        request, uid="owner", model_id="tools-model",
    ))
    assert result == "selected_device_unconfirmed"
