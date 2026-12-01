"""#9099: server-authoritative UI limits follow the verified administrator decision."""
import asyncio

from app import auth_ui_limits
from padiem_ai_core.pc_tool_limits import limits_for_admin


def _read():
    return asyncio.run(auth_ui_limits.verified_ui_limits(object(), "user"))


def test_verified_admin_receives_receiving_contract_limits_for_calendar_and_automation(monkeypatch):
    async def verified(_request, _user):
        return limits_for_admin(True)
    monkeypatch.setattr(auth_ui_limits, "verified_pc_tool_limits", verified)
    assert _read() == {
        "automation_name_chars": 256,
        "automation_expression_chars": 128,
        "calendar_memo_chars": 4000,
        "sidebar_search_chars": None,
        "chat_message_chars": None,
    }


def test_member_keeps_exact_existing_hints(monkeypatch):
    async def verified(_request, _user):
        return limits_for_admin(False)
    monkeypatch.setattr(auth_ui_limits, "verified_pc_tool_limits", verified)
    assert _read() == {
        "automation_name_chars": 120,
        "automation_expression_chars": 120,
        "calendar_memo_chars": 2000,
        "sidebar_search_chars": 80,
        "chat_message_chars": 8000,
    }


def test_unknown_and_failed_verification_never_look_like_admin(monkeypatch):
    async def broken(_request, _user):
        raise PermissionError("verification unavailable")
    monkeypatch.setattr(auth_ui_limits, "verified_pc_tool_limits", broken)
    assert _read()["automation_name_chars"] == 120
    assert _read()["calendar_memo_chars"] == 2000
    assert asyncio.run(auth_ui_limits.verified_ui_limits(object(), None))["sidebar_search_chars"] == 80


def test_ui_projection_is_not_a_receiving_contract():
    from app.calendar_contracts import MAX_CONTENT_CHARS
    from app.claw_automation_rules_routes import _bounded_text
    assert MAX_CONTENT_CHARS == 4000
    assert len(_bounded_text("x" * 128, 128)) == 128
