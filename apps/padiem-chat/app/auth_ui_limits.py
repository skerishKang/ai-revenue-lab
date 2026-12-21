"""Presentation-only, server-verified UI member/admin limits (#9099).

Only the canonical server-side PC/admin decision can produce None. The member
row is used for anonymous users, unverified status and lookup errors. These are
input hints, never authorization or a replacement for receiving-side N3 checks.
"""
from __future__ import annotations

from padiem_ai_core.tier_limits import MEMBER_LIMITS, for_pc_limits

from .member_grade_access import verified_pc_tool_limits
import logging
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)


_UI_FIELDS = {
    "automation_name_chars": "ui_automation_name_chars",
    "automation_expression_chars": "ui_automation_expression_chars",
    "calendar_memo_chars": "ui_calendar_memo_chars",
    "sidebar_search_chars": "ui_sidebar_search_chars",
    "chat_message_chars": "ui_chat_message_chars",
}


def _project(limits) -> dict[str, int | None]:
    return {public: getattr(limits, field) for public, field in _UI_FIELDS.items()}


async def verified_ui_limits(request, user_id: str | None) -> dict[str, int | None]:
    """Never trust a client tier, Max membership, email or a role hint."""
    if not isinstance(user_id, str) or not user_id:
        return _project(MEMBER_LIMITS)
    try:
        verified = await verified_pc_tool_limits(request, user_id)
        projected = _project(for_pc_limits(verified))
        if projected["automation_name_chars"] is None:
            # #9099 N3: canonical ClawSchedule/ClawAutomationRule domain
            # accepts at most 128 expression / 256 name characters; Calendar
            # work-log domain contract accepts at most 4,000 content chars.
            # Advertise those actual receiving bounds instead of promising
            # an unlimited UI that the server would reject at save time.
            projected.update(
                automation_name_chars=256,  # tier-limit-keep: 3 ClawAutomationRule receiving contract
                automation_expression_chars=128,  # tier-limit-keep: 3 ClawScheduleExpression grammar
                calendar_memo_chars=4000,  # tier-limit-keep: 3 CalendarWorkLog domain contract
            )
        return projected
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="auth_ui_limits", stage="verified_limits", exc=exc)
        return _project(MEMBER_LIMITS)
