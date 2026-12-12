"""Representative decision 2026-12-12 08:33: AI testers and administrators
are exempt from every Chat usage limit (unlimited), while usage recording
stays in place. Regular users are unchanged.

The exemption criteria are the existing authorities only: the users-table
ai_tester flag and the platform admin authority (stored ADMIN/SUPER_ADMIN
roles plus the legacy global/B66 platform admins). No beta-tester flag
exists in the Chat or shared-login schemas today, so there is no beta
account to resolve here; if one is added later, it joins this one check.
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable

ExemptCheck = Callable[[str], Awaitable[bool]]


def _row_value(row: Any) -> Any:
    if row is None:
        return None
    if isinstance(row, dict):
        return row.get("ai_tester")
    to_py = getattr(row, "to_py", None)
    if callable(to_py):
        converted = to_py()
        if isinstance(converted, dict):
            return converted.get("ai_tester")
    try:
        return dict(row).get("ai_tester")
    except (TypeError, ValueError):
        return None


async def _is_ai_tester(db: Any, user_id: str) -> bool:
    try:
        row = await db.prepare(
            "SELECT ai_tester FROM users WHERE id=?"
        ).bind(user_id).first()
    except Exception:
        return False
    return _row_value(row) == 1


def make_usage_exempt_check(db: Any, authority: Any) -> ExemptCheck | None:
    """Build the gate's exemption check, or None when no authority exists."""
    if db is None and authority is None:
        return None

    async def check(user_id: str) -> bool:
        if not user_id:
            return False
        if db is not None and await _is_ai_tester(db, user_id):
            return True
        if authority is not None:
            try:
                return bool(await authority.is_b66_platform_admin(user_id))
            except Exception:
                return False
        return False

    return check
