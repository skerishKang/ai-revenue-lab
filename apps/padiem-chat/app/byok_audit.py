"""#9346: BYOK credential audit events carry only action and outcome.

There is deliberately no key, envelope, endpoint, upstream body or free-text
column. A database that has not taken migration 162 simply skips the write;
the credential flow itself must not depend on the audit sink being present.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any

from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

ACTIONS = frozenset({"register", "delete", "verify"})
# #9911 keys: the two trash steps keep that vocabulary. Migration 175 adds a
# nullable ``trash_action`` column instead of rebuilding the table to widen the
# ``action`` CHECK, so ``restore`` is recorded as register + 'restore' and
# ``purge`` as delete + 'purge'. Every reader of ``action`` sees the same three
# values it did before #9911.
TRASH_ACTIONS = {"restore": "register", "purge": "delete"}
RESULTS = frozenset({"success", "failure"})
# #9864 PR2: scope/tier are closed vocabularies, never free text or key material.
SCOPES = frozenset({"self", "shared", "tier"})
TIERS = frozenset({"free", "plus", "pro", "max"})
BYOK_AUDIT_RETENTION_DAYS = 90  # tier-limit-keep: 1 decided BYOK audit period, not usage quota


async def record_credential_event(
    db: Any,
    *,
    user_id: str,
    provider_id: str,
    action: str,
    result: str,
    now: int | None = None,
    scope: str | None = None,
    tier: str | None = None,
) -> bool:
    """Record one audit row; return False when it cannot be written.

    A database that has not taken migration 169 (no scope/tier columns yet)
    falls back to the pre-169 insert shape: the event is still recorded,
    only the two new columns stay empty. Migration 175's ``trash_action``
    column degrades the same way, so a pre-175 database still records the
    parent action of a restore or purge.
    """
    if db is None or not user_id or not provider_id:
        return False
    trash_action = action if action in TRASH_ACTIONS else None
    action = TRASH_ACTIONS.get(action, action)
    if action not in ACTIONS or result not in RESULTS:
        raise ValueError("unsupported BYOK credential audit vocabulary")
    if scope is not None and scope not in SCOPES:
        raise ValueError("unsupported BYOK credential audit scope")
    if tier is not None and tier not in TIERS:
        raise ValueError("unsupported BYOK credential audit tier")
    stamp = time.time() if now is None else now
    created_at = (
        datetime.fromtimestamp(stamp, timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )
    try:
        await db.prepare(
            "INSERT INTO chat_custom_credential_events "
            "(user_id,provider_id,action,result,created_at,scope,tier,trash_action) "
            "VALUES(?,?,?,?,?,?,?,?)"
        ).bind(
            user_id,
            provider_id,
            action,
            result,
            created_at,
            scope,
            tier,
            trash_action,
        ).run()
        return True
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="byok_audit", stage="insert_trash_action", exc=exc)
    try:
        await db.prepare(
            "INSERT INTO chat_custom_credential_events "
            "(user_id,provider_id,action,result,created_at,scope,tier) VALUES(?,?,?,?,?,?,?)"
        ).bind(
            user_id,
            provider_id,
            action,
            result,
            created_at,
            scope,
            tier,
        ).run()
        return True
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="byok_audit", stage="insert_scope_tier", exc=exc)
    try:
        await db.prepare(
            "INSERT INTO chat_custom_credential_events "
            "(user_id,provider_id,action,result,created_at) VALUES(?,?,?,?,?)"
        ).bind(
            user_id,
            provider_id,
            action,
            result,
            created_at,
        ).run()
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="byok_audit", stage="insert_legacy", exc=exc)
        return False
    return True
