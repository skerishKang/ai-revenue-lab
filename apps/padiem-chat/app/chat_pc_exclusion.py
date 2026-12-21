"""Closed reasons for a Chat turn that did not receive PC tools.

The result is presentation-only: this module never creates a capability or
changes execution authorization. Each tool call still verifies the owner.
"""
from __future__ import annotations

from typing import Any
import logging
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)


async def pc_tool_omission_reason(
    request: Any, *, uid: str | None, model_id: str,
) -> str:
    """Distinguish route policy from an unconfirmed PC execution target."""
    from .chat_pc_drive import (
        PC_TOOL_EXCLUDED_MODEL_PREFIXES,
        _resolve_chat_owner, chat_pc_route_declares_tools,
    )

    if not uid:
        return "pc_not_verified"
    if not isinstance(model_id, str) or model_id.startswith(
        PC_TOOL_EXCLUDED_MODEL_PREFIXES
    ):
        return "model_excluded"
    if not await chat_pc_route_declares_tools(request, model_id):
        # A disabled or owner-excluded route is a policy exclusion. A route
        # with no tools capability is a different, non-policy limitation.
        state = request.app.state
        for name in ("b14_model_choice_resolver", "b14_catalog_source"):
            lister = getattr(getattr(state, name, None), "list_registered_models", None)
            if not callable(lister):
                continue
            try:
                rows = await lister()
            except Exception as exc:
                log_swallowed_failure(
                    _LOG, event="chat_pc_exclusion", stage="registered_model_lookup", exc=exc)
                continue
            if not isinstance(rows, list) or not rows:
                continue
            for row in rows:
                if not isinstance(row, dict) or row.get("model_id") != model_id:
                    continue
                if row.get("owner_excluded") is True or row.get("b14_enabled") is False:
                    return "model_excluded"
                return "model_without_tools"
        return "model_without_tools"

    try:
        from .pc_work_context import (
            SAVED_SELECTION_SELECTED,
            read_saved_device_selection,
        )
        from .pc_connection_state import (
            STATE_CHECK_FAILED, STATE_NONE, STATE_OFFLINE, STATE_PAUSED,
            resolve_pc_connection_state,
        )
        _session, _subject, workspace = await _resolve_chat_owner(request, uid)
        selection = await read_saved_device_selection(
            request, owner_id=uid, workspace_id=workspace,
        )
        selected = (
            selection.device_id
            if selection.status == SAVED_SELECTION_SELECTED else None
        )
        state = await resolve_pc_connection_state(
            request, owner_id=uid, device_id=selected,
        )
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="chat_pc_exclusion", stage="pc_work_context", exc=exc)
        return "pc_not_verified"
    if selected is not None and (
        state.state in (STATE_NONE, STATE_PAUSED, STATE_OFFLINE)
        or (state.state == STATE_CHECK_FAILED and not state.online)
    ):
        return "selected_device_unconfirmed"
    return "pc_not_verified"
