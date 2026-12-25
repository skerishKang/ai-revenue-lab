"""The connector token behind one Engine callback, proved again from Chat's own rows.

The Engine calls back about a run Chat staged. When the member's login has ended,
the run itself says whether a connector started it: its conversation id is derived
from the owner, the token and the day (see ``_ensure_chat_pc_drive_conversation``).
So the token is recomputed from the owner's live tokens, never read from the call.
A disconnected connector, a disconnected PC or a web run matches nothing.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import logging
from typing import Any

from .connector_conversation_id import connector_conversation_id
from .connector_token_account import (
    ConnectorTokenAccount, connector_token_account, connector_token_account_enabled,
    forget_connector_token, remember_verified_connector_token,
)
from .history import _row_to_dict
from .history_constants import CONNECTOR_RUN_TITLE_PREFIX
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)


def _utc_day(stored: Any) -> date:
    """The UTC day of a stored time. A time without an offset was written in UTC."""
    moment = datetime.fromisoformat(str(stored))
    if moment.tzinfo is None:
        return moment.date()
    return moment.astimezone(timezone.utc).date()


async def _run_origin(state: Any, *, owner_id: str, run_id: str) -> dict[str, Any] | None:
    return _row_to_dict(await state.account_data_db.prepare(
        "SELECT r.title AS title, c.id AS conversation_id, c.created_at AS created_at "
        "FROM claw_run_history r JOIN conversations c ON c.id=r.conversation_id AND c.user_id=r.user_id "
        "WHERE r.run_id=? AND r.user_id=? AND c.deleted_at IS NULL",
    ).bind(run_id, owner_id).first())


async def _live_run_token(request: Any, *, owner_id: str, run_id: str) -> str | None:
    from .mcp_gateway_account_routes import _paired_device

    state = request.app.state
    origin = await _run_origin(state, owner_id=owner_id, run_id=run_id)
    if not origin or not str(origin.get("title") or "").startswith(CONNECTOR_RUN_TITLE_PREFIX):
        return None
    made = _utc_day(origin["created_at"])
    # The day is taken just before the row is written, so it may be the day before.
    days = [made.isoformat(), (made - timedelta(days=1)).isoformat()]
    for token in await state.mcp_gateway_store.live_tokens(user_id=owner_id):
        if origin["conversation_id"] in [
                connector_conversation_id(owner_id, token["id"], day) for day in days]:
            paired = await _paired_device(request, owner_id, token["device_id"])
            return token["id"] if paired else None
    return None


async def connector_run_account(
    request: Any, *, subject_id: str, run_id: str,
) -> ConnectorTokenAccount | None:
    """The account for one signed Engine callback, or None (the refusal stands)."""
    forget_connector_token()
    state = request.app.state
    if not connector_token_account_enabled(state):
        return None
    try:
        owner_id = await state.control_plane_identity_authority.resolve_product_user_for_subject(
            product_id="b62", canonical_subject_id=subject_id)
        token_id = await _live_run_token(request, owner_id=owner_id, run_id=run_id)
    except Exception as exc:
        log_swallowed_failure(_LOG, event="connector_run_account", stage="run_token", exc=exc)
        return None
    if token_id is None:
        return None
    remember_verified_connector_token(owner_id=owner_id, token_id=token_id)
    account = await connector_token_account(state, owner_id=owner_id)
    if account is None or account.subject.subject_id != subject_id:
        forget_connector_token()
        return None
    return account
