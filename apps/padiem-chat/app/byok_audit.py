"""#9346: BYOK credential audit events carry only action and outcome.

There is deliberately no key, envelope, endpoint, upstream body or free-text
column. A database that has not taken migration 162 simply skips the write;
the credential flow itself must not depend on the audit sink being present.
"""
from __future__ import annotations

import time
from typing import Any

ACTIONS = frozenset({"register", "delete", "verify"})
RESULTS = frozenset({"success", "failure"})


async def record_credential_event(
    db: Any,
    *,
    user_id: str,
    provider_id: str,
    action: str,
    result: str,
    now: int | None = None,
) -> bool:
    """Record one audit row; return False when it cannot be written."""
    if db is None or not user_id or not provider_id:
        return False
    if action not in ACTIONS or result not in RESULTS:
        raise ValueError("unsupported BYOK credential audit vocabulary")
    try:
        await db.prepare(
            "INSERT INTO chat_custom_credential_events "
            "(user_id,provider_id,action,result,created_at) VALUES(?,?,?,?,?)"
        ).bind(
            user_id,
            provider_id,
            action,
            result,
            int(time.time() if now is None else now),
        ).run()
    except Exception:
        return False
    return True
