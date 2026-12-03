"""Connector read output as model context, cut by the caller's grade row (#9097).

A connector read's JSON goes into the model's context. The member row keeps the
cut that has always been there. The verified administrator row has no cut of
ours, so the whole output reaches the model, and a refusal there is the model's
own error. An unknown or unreadable grade is the member row.
"""
from __future__ import annotations

from padiem_ai_core.tier_limits import MEMBER_LIMITS, for_pc_limits

from .member_grade_access import verified_pc_tool_limits

_TRUNCATED_MARK = " …(잘림)"


async def connector_result_context_chars(request, uid) -> int | None:
    """The grade row's cut for one connector result; `None` means no cut of ours."""
    try:
        limits = for_pc_limits(await verified_pc_tool_limits(request, uid))
    except Exception:
        limits = MEMBER_LIMITS
    return limits.connector_result_context_chars


def cut_connector_result(result_json: str, limit: int | None) -> str:
    """`result_json` cut to `limit` characters with the mark; `None` keeps it whole."""
    if limit is None or len(result_json) <= limit:
        return result_json
    return result_json[:limit] + _TRUNCATED_MARK
