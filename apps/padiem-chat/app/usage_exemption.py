"""Representative decision 2026-12-12 08:33: AI testers and administrators
are exempt from every Chat usage limit (unlimited), while usage recording
stays in place. Regular users are unchanged.

Representative decision 2026-12-12 18:30 extends the same exemption, for
the test period, to members whose approved grade is plus, pro or max.
Only an approved membership counts (the same rule as the grade resolver);
a pending tier is judged as Free and stays limited.

The exemption criteria are the existing authorities only: the users-table
ai_tester flag, the platform admin authority (stored ADMIN/SUPER_ADMIN
roles plus the legacy global/B66 platform admins) and the member store's
runtime access record. No beta-tester flag exists in the Chat or
shared-login schemas today, so there is no beta account to resolve here;
if one is added later, it joins this one check.
"""
from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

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
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="usage_exemption", stage="is_ai_tester", exc=exc)
        return False
    return _row_value(row) == 1


_PAID_GRADES = ("plus", "pro", "max")


async def _is_approved_paid_member(member_store: Any, user_id: str) -> bool:
    read = getattr(member_store, "runtime_access", None)
    if not callable(read):
        return False
    try:
        access = await read(user_id)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="usage_exemption", stage="is_approved_paid_member", exc=exc)
        return False
    # Same approved-grade rule as the member grade resolver: only an
    # approved membership counts, so a pending tier is judged as Free.
    if not isinstance(access, dict) or access.get("status") != "approved":
        return False
    tier = access.get("tier")
    return isinstance(tier, str) and tier.lower() in _PAID_GRADES


def make_usage_exempt_check(
    db: Any, authority: Any, member_store: Any = None
) -> ExemptCheck | None:
    """Build the gate's exemption check, or None when no authority exists."""
    if db is None and authority is None and member_store is None:
        return None

    async def check(user_id: str) -> bool:
        if not user_id:
            return False
        if db is not None and await _is_ai_tester(db, user_id):
            return True
        if authority is not None:
            try:
                if bool(await authority.is_b66_platform_admin(user_id)):
                    return True
            except Exception as exc:
                log_swallowed_failure(
                    _LOG, event="usage_exemption", stage="check", exc=exc)
        if member_store is not None and await _is_approved_paid_member(
            member_store, user_id
        ):
            return True
        return False

    return check
