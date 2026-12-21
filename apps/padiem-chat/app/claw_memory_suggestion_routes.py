"""Account-owned, fail-closed settings and one-off memory suggestion preview.

The only persistent writes in this module are a preference bit and an
owner/conversation offer marker. Neither contains memory facts or excerpts.
Actual memory approval remains exclusively with the pre-existing memory API.
"""
from __future__ import annotations

import logging

from starlette.responses import JSONResponse

from .approved_memory import MAX_APPROVED_MEMORIES

# Keep the shipped threshold, but name it for the user-turn cadence rather
# than coupling the policy name to the approved-memory list page size.
MIN_USER_TURNS_FOR_SUGGESTION = 30  # tier-limit-keep: 3 existing suggestion cadence from #9435, not a new grade limit
from .claw_memory_routes import (
    _NO_STORE_HEADERS, _read_json_body, _resolve_memory_workspace,
)
from .claw_memory_suggestion_policy import candidate_from_owner_rows
from .d1_rows import rows_from_result
from .history_constants import PRODUCT_SCOPE_CHAT
from .history_rows import _changed_rows, _row_to_dict
from .history_text import _now_iso
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)


def _reply(data, status=200):
    return JSONResponse(data, status_code=status, headers=_NO_STORE_HEADERS)


def _statement(db, sql, *params):
    return db.prepare(sql).bind(*params)


async def _enabled(db, uid):
    row = _row_to_dict(await _statement(
        db,
        "SELECT s.enabled FROM users u LEFT JOIN claw_memory_suggestion_state s "
        "ON s.user_id=u.id AND s.scope='account' WHERE u.id=?", uid,
    ).first())
    if row is None:
        return None
    return row["enabled"] is None or bool(row["enabled"])


async def memory_suggestion_view(request, uid, *, force_view=None):
    db = getattr(request.app.state, "account_data_db", None)
    if db is None or getattr(request.app.state, "history_store", None) is None:
        return _reply({"ok": False, "error": {"code": "suggestion_unavailable"}}, 503)
    try:
        workspace = await _resolve_memory_workspace(request, uid)
        if workspace is None:
            return _reply({"ok": False, "error": {"code": "suggestion_unavailable"}}, 503)
        if request.method == "PATCH":
            data = await _read_json_body(request)
            if isinstance(data, JSONResponse):
                return data
            if set(data) != {"enabled"} or type(data["enabled"]) is not bool:
                return _reply({"ok": False, "error": {"code": "invalid_suggestion_setting"}}, 400)
            result = await _statement(
                db,
                "INSERT INTO claw_memory_suggestion_state "
                "(user_id,scope,enabled,recorded_at) "
                "SELECT id,'account',?,? FROM users WHERE id=? "
                "ON CONFLICT(user_id,scope) DO UPDATE SET "
                "enabled=excluded.enabled,recorded_at=excluded.recorded_at",
                int(data["enabled"]), _now_iso(), uid,
            ).run()
            if _changed_rows(result) != 1:
                return _reply({"ok": False, "error": {"code": "suggestion_unavailable"}}, 503)
            return _reply({"ok": True, "enabled": data["enabled"]})
        enabled = await _enabled(db, uid)
        if enabled is None:
            return _reply({"ok": False, "error": {"code": "suggestion_unavailable"}}, 503)
        if force_view == "preferences":
            return _reply({"ok": True, "enabled": enabled})
        if request.query_params.get("view") != "suggestion" or not enabled:
            return _reply({"ok": True, "proposal": None})
        cid = request.query_params.get("conversation_id")
        if not isinstance(cid, str) or not cid:
            return _reply({"ok": False, "error": {"code": "invalid_conversation"}}, 400)

        # A fixed server-side SELECT makes the user role and account authority
        # proof. No client role flags, assistant answer, tool response or
        # external document enters the candidate selector.
        rows = rows_from_result(await _statement(
            db,
            "SELECT m.role,m.content FROM messages m "
            "JOIN conversations c ON c.id=m.conversation_id "
            "WHERE c.id=? AND c.user_id=? AND c.product_scope=? "
            "AND c.deleted_at IS NULL AND m.role='user' "
            "ORDER BY m.sequence_number DESC LIMIT ?",
            cid, uid, PRODUCT_SCOPE_CHAT, MIN_USER_TURNS_FOR_SUGGESTION,
        ).all())
        if len(rows) < MIN_USER_TURNS_FOR_SUGGESTION:
            return _reply({"ok": True, "proposal": None})
        proposal = candidate_from_owner_rows(rows)
        if proposal is None:
            return _reply({"ok": True, "proposal": None})
        # A previously approved identical fact is not a new suggestion.
        previous = await _statement(
            db,
            "SELECT id FROM claw_approved_memory "
            "WHERE user_id=? AND workspace_id=? AND status='approved' "
            "AND note=? LIMIT ?",
            uid, workspace, proposal["note"], MAX_APPROVED_MEMORIES,
        ).first()
        if previous is not None:
            return _reply({"ok": True, "proposal": None})

        # The offer is claimed ONCE for this owner/conversation across workers
        # before a browser sees it. Its row never stores the proposed fact.
        scope = "conversation:" + cid
        claimed = await _statement(
            db,
            "INSERT INTO claw_memory_suggestion_state "
            "(user_id,scope,enabled,recorded_at) "
            "SELECT ?,?,1,? WHERE EXISTS(SELECT 1 FROM users WHERE id=?) "
            "AND NOT EXISTS(SELECT 1 FROM claw_memory_suggestion_state "
            "WHERE user_id=? AND scope='account' AND enabled=0) "
            "ON CONFLICT(user_id,scope) DO NOTHING",
            uid, scope, _now_iso(), uid, uid,
        ).run()
        if _changed_rows(claimed) != 1:
            return _reply({"ok": True, "proposal": None})
        return _reply({"ok": True, "proposal": proposal})
    except Exception as exc:
        # No error text from SQL/records reaches the browser.
        log_swallowed_failure(
            _LOG, event="claw_memory_suggestion_routes", stage="memory_suggestion_view", exc=exc)
        return _reply({"ok": False, "error": {"code": "suggestion_unavailable"}}, 503)
