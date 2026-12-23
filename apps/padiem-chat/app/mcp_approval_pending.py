"""#10306: one owner-scoped read of pending PC-work approvals.

The first conversations page already runs on the Chat screen; it carries the
pending count there instead of adding another first-screen request. The same
index links each waiting approval to the connector conversation it belongs to,
without storing a second mapping.
"""
from __future__ import annotations

import hashlib
import logging
import re

from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}\Z")


def conversation_id_for_approval(user_id: str, approval: dict) -> str:
    """The connector conversation id derived from account, token and UTC day."""
    day = str(approval.get("created_at") or "")[:10]  # tier-limit-keep: 3 정해진 형식의 자리, 사용량 상한 아님
    token_id = approval.get("token_id")
    if (not isinstance(user_id, str) or not user_id
            or not isinstance(token_id, str) or not token_id
            or not _DAY.fullmatch(day)):
        return ""
    digest = hashlib.sha256(
        ("chat-pc-drive-conversation:" + user_id + ":" + token_id + ":" + day).encode("utf-8")
    ).hexdigest()
    return "chat_" + digest[:32]  # tier-limit-keep: 3 정해진 형식의 자리, 사용량 상한 아님


def approval_conversation_index(user_id: str, approvals) -> dict[str, str]:
    """Map conversation id -> first waiting approval id, oldest first."""
    index: dict[str, str] = {}
    for approval in approvals or ():
        if not isinstance(approval, dict) or approval.get("status") != "pending":
            continue
        approval_id = approval.get("id")
        conversation_id = conversation_id_for_approval(user_id, approval)
        if (isinstance(approval_id, str) and approval_id and conversation_id
                and conversation_id not in index):
            index[conversation_id] = approval_id
    return index


async def pending_approvals_for_owner(request, user_id: str) -> list[dict]:
    """Pending approvals readable by this owner; failures never fail the page."""
    store = getattr(getattr(request, "app", None), "state", None)
    store = getattr(store, "mcp_gateway_store", None)
    lister = getattr(store, "list_approvals", None)
    if not callable(lister):
        return []
    try:
        approvals = await lister(user_id=user_id)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="mcp_approval_pending", stage="list_approvals", exc=exc)
        return []
    return [approval for approval in approvals or ()
            if isinstance(approval, dict) and approval.get("status") == "pending"]


__all__ = [
    "approval_conversation_index", "conversation_id_for_approval",
    "pending_approvals_for_owner",
]
