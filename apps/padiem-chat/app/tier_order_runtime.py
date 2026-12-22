"""Chat follows the model server's grade order — one place decides order (#10261).

The route resolution refreshes the order from the model server once per user
request, through the connection the app composed onto its state
(``request.app.state.b14_tier_order_source``):

* the answer is parsed and kept as the last good order of this process, and
  as this request's snapshot, so one request finishes on one order table;
* a model server that cannot be reached inside the short wait, refuses or
  answers a malformed document keeps the last good order (logged once per
  reason code) — the request never fails because the order read failed;
* before any order was ever fetched, Chat answers the registry order exactly
  as before (no stored override).
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
import logging

_LOG = logging.getLogger(__name__)
GRADES = ("free", "plus", "pro", "max", "admin")
_LAST_GOOD: dict[str, "GradeOrder"] | None = None
_LAST_ERROR_CODE: str | None = None
_REQUEST_ORDERS: ContextVar[tuple[object, dict[str, "GradeOrder"] | None] | None] = ContextVar(
    "padiem_tier_order_request_orders", default=None,
)


@dataclass(frozen=True)
class GradeOrder:
    order: tuple[str, ...]
    image_order: tuple[str, ...]


def reset() -> None:
    """Forget the cached order (tests and a fresh process)."""
    global _LAST_GOOD, _LAST_ERROR_CODE
    _LAST_GOOD = None
    _LAST_ERROR_CODE = None
    _REQUEST_ORDERS.set(None)


def _parse(payload: object) -> dict[str, GradeOrder]:
    effective = payload.get("effective") if isinstance(payload, dict) else None
    if not isinstance(effective, dict) or not effective:
        raise ValueError("effective")
    orders: dict[str, GradeOrder] = {}
    for grade, entry in effective.items():
        if grade not in GRADES or not isinstance(entry, dict):
            raise ValueError("grade")
        order, image_order = entry.get("order"), entry.get("image_order")
        if (not isinstance(order, list)
                or not all(isinstance(model_id, str) and model_id for model_id in order)
                or not isinstance(image_order, list)
                or not all(isinstance(model_id, str) and model_id for model_id in image_order)):
            raise ValueError("order")
        orders[grade] = GradeOrder(tuple(order), tuple(image_order))
    return orders


def current_grade_orders() -> dict[str, GradeOrder] | None:
    """This request's order snapshot, else the last fetched order."""
    scoped = _REQUEST_ORDERS.get()
    if scoped is not None:
        return scoped[1]
    return _LAST_GOOD


async def refresh_grade_orders(source) -> dict[str, GradeOrder] | None:
    """Fetch the current order once; keep the last good answer on any failure."""
    global _LAST_GOOD, _LAST_ERROR_CODE
    if source is None:
        return _LAST_GOOD
    from .b14_tier_order_source import TierOrderUnavailable

    try:
        payload = await source.fetch()
        orders = _parse(payload)
    except (TierOrderUnavailable, ValueError) as exc:
        code = getattr(exc, "code", "b14_tier_order_invalid_response")
        if code != _LAST_ERROR_CODE:
            _LOG.warning(
                "tier_order_unavailable code=%s kept_last_good=%s",
                code, _LAST_GOOD is not None,
            )
            _LAST_ERROR_CODE = code
        return _LAST_GOOD
    _LAST_GOOD = orders
    _LAST_ERROR_CODE = None
    return orders


async def refresh_from_request(request) -> dict[str, GradeOrder] | None:
    """Read the order once for this request from ``request.app.state``.

    The same request object answers its own snapshot, so every helper that
    resolves a route during that request sees one table and one read.
    """
    scoped = _REQUEST_ORDERS.get()
    if scoped is not None and scoped[0] is request:
        return scoped[1]
    app = getattr(request, "app", None)
    app_state = getattr(app, "state", None)
    source = getattr(app_state, "b14_tier_order_source", None)
    orders = await refresh_grade_orders(source)
    _REQUEST_ORDERS.set((request, orders))
    return orders


def cached_primary(grade: str) -> str | None:
    """The grade's primary from the current order snapshot, or ``None``."""
    orders = current_grade_orders()
    if not orders:
        return None
    entry = orders.get(grade)
    if entry is None or not entry.order:
        return None
    return entry.order[0]


def cached_order(grade: str) -> tuple[str, ...] | None:
    """The grade's full enabled order from the current snapshot, or ``None``."""
    orders = current_grade_orders()
    if not orders or grade not in orders:
        return None
    return orders[grade].order


def cached_image_order(grade: str) -> tuple[str, ...] | None:
    orders = current_grade_orders()
    if not orders or grade not in orders:
        return None
    return orders[grade].image_order
