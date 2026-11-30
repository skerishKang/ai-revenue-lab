"""Fixed reasons for withholding PC tools on a Chat turn."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.chat_pc_note import (
    PC_TOOL_OMISSION_MESSAGES, orchestration_pc_omission_reason, pc_turn_note,
)
from app import chat_pc_exclusion, chat_pc_drive


@pytest.mark.parametrize("reason", [
    "project_turn", "model_without_tools", "model_excluded",
    "selected_device_unconfirmed", "pc_not_verified",
])
def test_fixed_omission_reason_visible_and_does_not_invent_pc_access(reason):
    sentence = pc_turn_note((), pc_connected=True, omitted_reason=reason)
    assert reason in sentence
    assert PC_TOOL_OMISSION_MESSAGES[reason] in sentence
    assert "도구 미제공" in sentence


def test_reconnect_guidance_only_for_unverified_pc():
    for reason, message in PC_TOOL_OMISSION_MESSAGES.items():
        if reason == "pc_not_verified":
            assert "다시 로그인" in message
        else:
            assert "다시 로그인" not in message
            assert "Claw)의 연결 상태" not in message


def test_present_tool_has_precedence_over_omission_reason():
    assert "도구 미제공" not in pc_turn_note(
        (object(),), pc_connected=True, omitted_reason="model_excluded",
    )


def test_explicit_model_policy_exclusion(monkeypatch):
    monkeypatch.setattr(
        chat_pc_drive, "PC_TOOL_EXCLUDED_MODEL_PREFIXES", ("excluded/",),
    )
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    result = asyncio.run(chat_pc_exclusion.pc_tool_omission_reason(
        request, uid="owner", model_id="excluded/route",
    ))
    assert result == "model_excluded"


def test_missing_tools_capability_has_distinct_reason(monkeypatch):
    async def no_tools(*args, **kwargs):
        return False

    monkeypatch.setattr(chat_pc_drive, "chat_pc_route_declares_tools", no_tools)

    class Catalog:
        async def list_registered_models(self):
            return [{
                "model_id": "ordinary",
                "capabilities": [],
                "b14_enabled": True,
                "owner_excluded": False,
            }]

    state = SimpleNamespace(b14_model_choice_resolver=Catalog())
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    result = asyncio.run(chat_pc_exclusion.pc_tool_omission_reason(
        request, uid="owner", model_id="ordinary",
    ))
    assert result == "model_without_tools"


def test_owner_excluded_route_has_distinct_reason(monkeypatch):
    async def no_tools(*args, **kwargs):
        return False

    monkeypatch.setattr(chat_pc_drive, "chat_pc_route_declares_tools", no_tools)

    class Catalog:
        async def list_registered_models(self):
            return [{
                "model_id": "ordinary",
                "capabilities": ["tools"],
                "b14_enabled": True,
                "owner_excluded": True,
            }]

    request = SimpleNamespace(app=SimpleNamespace(
        state=SimpleNamespace(b14_model_choice_resolver=Catalog()),
    ))
    result = asyncio.run(chat_pc_exclusion.pc_tool_omission_reason(
        request, uid="owner", model_id="ordinary",
    ))
    assert result == "model_excluded"


@pytest.mark.parametrize("internal,expected", [
    ("selection_unconfirmed", "selected_device_unconfirmed"),
    ("requested_device_mismatch", "selected_device_unconfirmed"),
    ("session_unresolved", "pc_not_verified"),
    ("tool_unavailable_no_target", "pc_not_verified"),
    ("mesh_grant_unavailable", "pc_not_verified"),
    ("turn_names_no_pc", None),
])
def test_orchestration_lane_reports_only_actual_closed_reasons(internal, expected):
    reason = orchestration_pc_omission_reason(internal)
    assert reason == expected
    if reason is not None:
        assert reason in pc_turn_note((), pc_connected=True, omitted_reason=reason)
