"""The Designer's one import point for the shared grade row (#9101).

The grade table lives in the shared Core package (``padiem_ai_core.tier_limits``).
The Designer is run from this repository, so when Core is not installed the
repository's own copy is used, the same way :mod:`app.identity` loads the B62
session authority from the repository.

The Designer has no administrator verdict of its own. Every request is a
member request unless the deployment hands ``build_app`` a ``limits_for``
callable that returns the verified administrator row; anything else, including
an exception or an unknown value, keeps the member row.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Awaitable, Callable

_CORE_ROOT = Path(__file__).resolve().parents[3] / "packages" / "padiem-ai-core"

try:
    import padiem_ai_core.tier_limits as _tier_limits
except ImportError:  # pragma: no cover - depends on how the app is run
    # Core is absent, or an older installed copy has no grade table: use this
    # repository's own copy, first on the path so it wins over the old one.
    for _name in [n for n in sys.modules if n == "padiem_ai_core" or n.startswith("padiem_ai_core.")]:
        del sys.modules[_name]
    sys.path.insert(0, str(_CORE_ROOT))
    import padiem_ai_core.tier_limits as _tier_limits

MEMBER_LIMITS = _tier_limits.MEMBER_LIMITS
ADMIN_LIMITS = _tier_limits.ADMIN_LIMITS
TierLimits = _tier_limits.TierLimits
DESIGNER_MODEL_REQUEST_SECONDS_MEMBER = _tier_limits.DESIGNER_MODEL_REQUEST_SECONDS_MEMBER

#: Decides the grade row for one request: ``(request, identity) -> row``.
LimitsResolver = Callable[[Any, Any], Awaitable[Any]]


def clip(text: str, bound: int | None) -> str:
    """Cut to a member bound; the administrator row has none (``None``)."""

    return text if bound is None else text[:bound]


async def resolve_limits(
    resolver: LimitsResolver | None, request: Any, identity: Any
) -> TierLimits:
    """Only the verified administrator row opens the bounds; all else is a member."""

    if resolver is None:
        return MEMBER_LIMITS
    try:
        row = await resolver(request, identity)
    except Exception:
        return MEMBER_LIMITS
    return ADMIN_LIMITS if row is ADMIN_LIMITS else MEMBER_LIMITS
