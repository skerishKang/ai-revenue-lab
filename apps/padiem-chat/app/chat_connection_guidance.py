"""Server-authored direct guidance when a required connection is absent.

A turn that asks for PC work while the server already knows this account has
no usable PC connection must not wait on a model answer. The model does not
know the exact connection state, so it produced a different long sentence on
every request. This module decides the one short, locale-aware sentence and
also keeps Google connector (Drive/Gmail/Calendar) questions on their own
connection guidance instead of mixing in the PC sentence.

No authority is created here: the existing ``chat_pc_connection_available``
and connector grant decision remain the only truth reads.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import Any

from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)


async def direct_connection_guidance(
    request: Any,
    *,
    uid: str | None,
    user_text: Any,
    requested_device: bool = False,
    project_turn: bool = False,
    pc_available: bool | None = None,
) -> str | None:
    """One direct answer when the turn needs a connection this account lacks.

    Order matters: a named Google connector or an active connected connector
    turn stays on the connector path; a PC sentence is returned only for a
    clearly PC-pointing request and only when the server verified this account
    has zero PC connections. Offline/check-failed states keep the existing
    flow. A project turn keeps its existing path.
    """

    if project_turn or not isinstance(user_text, str) or not user_text.strip():
        return None
    from .chat_connector_tools import (
        connector_connect_guidance,
        google_connector_turn_for_text,
    )

    connector_note = await connector_connect_guidance(
        request, uid=uid, user_text=user_text,
    )
    if connector_note is not None:
        return connector_note
    if await google_connector_turn_for_text(
        request, uid=uid, user_text=user_text,
    ):
        return None
    from .phone_file_lane import (
        has_active_phone, phone_not_connected_text, says_pc, says_phone,
    )

    if uid is not None and says_phone(user_text) and not says_pc(user_text):
        from .pc_work_context import linked_pc_targets

        links = await linked_pc_targets(request, uid)
        if links is not None and not has_active_phone(links):
            return phone_not_connected_text(request)
    from .chat_pc_note import pc_no_connection_text, pc_request_requires_pc

    if not pc_request_requires_pc(user_text):
        return None
    if pc_available is True:
        return None
    from .chat_pc_drive import PC_CONNECTION_NONE, chat_pc_connection_state

    if await chat_pc_connection_state(request, uid=uid) != PC_CONNECTION_NONE:
        return None
    return pc_no_connection_text(request)


def _sse(event: str, payload: dict[str, Any]) -> bytes:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {data}\n\n".encode("utf-8")


def direct_note_sse_response(
    answer: str,
    *,
    timing: Any,
    uid: str | None,
    store: Any,
    conversation_id: str | None,
    user_text: str | None,
):
    """The complete SSE turn for one direct note (delta, save, done)."""
    from starlette.responses import StreamingResponse

    from .history import PRODUCT_SCOPE_CHAT

    async def note_iterator():
        yield _sse("delta", {"delta": answer})
        done_payload: dict[str, Any] = {"done": True}
        if uid is not None and store is not None and user_text:
            try:
                saved_id = await store.append_exchange(
                    uid, conversation_id, user_text, answer,
                    product_scope=PRODUCT_SCOPE_CHAT,
                )
            except Exception as exc:
                log_swallowed_failure(
                    _LOG, event="chat_connection_guidance",
                    stage="append_exchange", exc=exc,
                )
                saved_id = None
            if saved_id is not None:
                done_payload["conversation_id"] = saved_id
        yield _sse("done", done_payload)

    async def timing_iterator():
        try:
            async for chunk in note_iterator():
                yield chunk
        finally:
            timing.emit()

    return StreamingResponse(
        timing_iterator(),
        status_code=200,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-store", "X-Accel-Buffering": "no"},
    )


async def api_chat_stream_connection_guide(
    request: Any,
    timing: Any,
    uid: str | None,
    raw: Any,
    browser_project_id: Any,
    user_text: str,
    conversation_id: str | None,
    store: Any,
):
    """Direct SSE answer for the Chat stream route, or None to continue."""
    answer = await direct_connection_guidance(
        request,
        uid=uid,
        user_text=user_text,
        requested_device=bool(isinstance(raw, Mapping) and raw.get("device_id")),
        project_turn=browser_project_id is not None,
    )
    if answer is None:
        return None
    return direct_note_sse_response(
        answer, timing=timing, uid=uid, store=store,
        conversation_id=conversation_id, user_text=user_text,
    )


async def orchestration_connection_guide(
    request: Any,
    *,
    uid: str | None,
    user_text: Any,
    raw: Any,
    pc_context: Any,
    conversation_id: str | None,
    save_terminal_history: Any,
):
    """Direct JSON answer for the orchestration route, or None to continue."""
    answer = await direct_connection_guidance(
        request,
        uid=uid,
        user_text=user_text,
        requested_device=bool(isinstance(raw, Mapping) and raw.get("device_id")),
        pc_available=(
            True if isinstance(pc_context, Mapping) and pc_context.get("pc_tools")
            else None
        ),
    )
    if answer is None:
        return None
    from starlette.responses import JSONResponse

    saved_id = None
    notice_fields: dict[str, str] = {}
    if callable(save_terminal_history):
        outcome = await save_terminal_history(
            request, user_id=uid, conversation_id=conversation_id,
            user_text=user_text, answer=answer,
        )
        if isinstance(outcome, str):
            saved_id = outcome
        else:
            saved_id = getattr(outcome, "conversation_id", None)
            notice_fields = dict(getattr(outcome, "notice_fields", None) or {})
    payload: dict[str, Any] = {
        "answer": answer,
        "orchestration": {
            "events": [], "approval_pause": None, "continuation_ref": None,
        },
        "decision_status": "completed",
    }
    payload.update(notice_fields)
    if saved_id is not None:
        payload["conversation_id"] = saved_id
    return JSONResponse(payload)
