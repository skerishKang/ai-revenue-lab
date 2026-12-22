"""#5009: B66 CGI grade -> model map, single truth for the three B66 lanes.

Grade models follow the shared executable product-tier declarations.
The test-phase Google decision (2026-10-25) therefore reaches every B66 lane.
Labels are B66 product names. The raw B14 catalog is untouched.

The browser never chooses the model freely: each lane matches the requested
tier against this map server-side and refuses anything else.
"""
from __future__ import annotations

import logging

from starlette.requests import Request

from padiem_control_plane.product_tier_routes import ProductTierLabel
from padiem_control_plane.product_tier_routes_private import (
    effective_active_route_for,
    tier_image_order,
)
from . import tier_order_runtime
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

B66_GRADES = ("free", "plus", "pro", "max")

B66_GRADE_MODEL_IDS = {
    tier: route.model_id
    for tier, label in (
        ("free", ProductTierLabel.FREE), ("plus", ProductTierLabel.PLUS),
        ("pro", ProductTierLabel.PRO), ("max", ProductTierLabel.MAX),
    )
    if (route := effective_active_route_for(label)) is not None and route.model_id
}

B66_GRADE_NAMES = {
    "free": "시지아이 Free",
    "plus": "시지아이 Plus",
    "pro": "시지아이 Pro",
    "max": "시지아이 Max",
}

B66_ADMIN_GRADE = "admin"
B66_ADMIN_NAME = "Padiem 관리자"


def b66_grade_model_id(tier: object) -> str | None:
    """Return the static grade model for a B66 tier, or ``None`` when unknown."""
    if not isinstance(tier, str):
        return None
    if tier in B66_GRADES:
        order = tier_order_runtime.cached_order(tier)
        if order is not None:
            return order[0] if order else None
    return B66_GRADE_MODEL_IDS.get(tier)


def b66_grade_image_model_ids(tier: object) -> tuple[str, ...]:
    """The grade's ordered image models (Owner decision 2026-12-17), or ``()``.

    Read from the private registry with the grade routes above. B14 moves an
    image request to this order, so a reader that checks which model answered
    accepts any model in it.
    """
    if not isinstance(tier, str) or tier not in B66_GRADES:
        return ()
    order = tier_order_runtime.cached_image_order(tier)
    if order is not None:
        return order
    return tier_image_order(tier)


async def b66_grade_model_id_for_request(request: Request, tier: object) -> str | None:
    """Return the centrally routed B66 grade model, or ``None`` when denied.

    A missing central row keeps the static B66 map. A disabled or unavailable
    central row fails closed; the route is never widened to another grade.
    """
    if not isinstance(tier, str):
        return None
    await tier_order_runtime.refresh_from_request(request)
    static_model = b66_grade_model_id(tier)
    if static_model is None:
        return None
    from .central_model_route_runtime import resolve_tier_route

    resolution = await resolve_tier_route(
        request, product="b66", tier=tier.upper(), static_primary=static_model,
    )
    return resolution.model_id if resolution.ok else None


async def b66_verified_admin(request: Request, user_id: str) -> bool:
    """Centrally verified Google admin, same store that gates B66 admin APIs."""
    store = getattr(request.app.state, "b66_member_admin_store", None)
    is_admin = getattr(store, "is_google_admin", None) if store is not None else None
    if callable(is_admin) and isinstance(user_id, str) and user_id:
        try:
            return await is_admin(user_id) is True
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="b66_grade_models", stage="b66_verified_admin", exc=exc)
            return False
    return False


def b66_tier_grant_permits(
    access: object, model_id: object, grade_model_id: object = None,
) -> bool:
    """Whether the product-local per-grade grant list permits this model.

    The selected grade's own model is the administrator's approved route for
    that product/grade, so the product-local grant list never silently removes
    it from the grade it belongs to. Every other member-chosen model keeps the
    existing product grant restriction, and the global model OFF list is
    enforced separately before this check.
    """
    if not isinstance(access, dict) or access.get("active_policy") is not True:
        return True
    allowed = access.get("model_ids")
    if not isinstance(allowed, list):
        return True
    if not isinstance(model_id, str) or not model_id:
        return False
    if model_id in allowed:
        return True
    return isinstance(grade_model_id, str) and model_id == grade_model_id


__all__ = [
    "B66_ADMIN_GRADE",
    "B66_ADMIN_NAME",
    "B66_GRADE_MODEL_IDS",
    "B66_GRADE_NAMES",
    "B66_GRADES",
    "b66_grade_image_model_ids",
    "b66_grade_model_id",
    "b66_grade_model_id_for_request",
    "b66_tier_grant_permits",
    "b66_verified_admin",
]
