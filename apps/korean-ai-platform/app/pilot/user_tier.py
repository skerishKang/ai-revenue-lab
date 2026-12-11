"""Request grade (``user_tier``) for the Lovetree windows (lovetree-4.0 #2528).

Lovetree's server derives the grade from its own member record and sends it as
the optional ``user_tier`` request field; the shared app key already
authenticates that caller. The agreed grades are ``free``, ``plus``, ``pro``,
``max`` and ``admin``. A per-user daily count (the assistant window) is judged
for a ``free`` only; the other grades skip it.

The translate window's count is app-wide and protects the provider, so it does not
read the grade: translate only records it in the ledger.

An absent or unknown value is ``free`` and is never an error, so an older caller
keeps today's behaviour. Nothing here relaxes the whole-call time budget, the
request size bounds or the provider protection: those do not read the grade.
"""
from __future__ import annotations

from typing import Any

USER_TIER_FIELD = "user_tier"
USER_TIER_FREE = "free"
USER_TIERS = (USER_TIER_FREE, "plus", "pro", "max", "admin")
_KNOWN_USER_TIERS = frozenset(USER_TIERS)


def normalize_user_tier(value: Any) -> str:
    """Return a known grade; anything else (absent, wrong type, wrong value) is free."""
    if isinstance(value, str) and value in _KNOWN_USER_TIERS:
        return value
    return USER_TIER_FREE


def daily_limit_applies(tier: Any) -> bool:
    """Only free is judged against a per-user daily count (not translate's app-wide count)."""
    return normalize_user_tier(tier) == USER_TIER_FREE
