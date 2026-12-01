"""Reuse the verified product row across the service-proof boundary (#9100)."""
from __future__ import annotations

from starlette.requests import Request

from padiem_ai_core.tier_limits import ADMIN_LIMITS, MEMBER_LIMITS, current_model_limits
from .service_proof import service_proof_denial


async def bind_model_tool_limits(request: Request, raw: object) -> None:
    """Only a literal claim inside the authenticated body may select admin.

    The shared caller proof authenticates the trusted server's declaration,
    not an arbitrary HTTP header or the product routing tier. Missing, invalid,
    or unreadable proof always selects the member row, including mock mode.
    The endpoint's existing authorization denial still applies independently.
    """
    current_model_limits.set(MEMBER_LIMITS)
    routing = raw.get("business14") if isinstance(raw, dict) else None
    if not isinstance(routing, dict) or routing.get("verified_admin") is not True:
        return
    try:
        denial = await service_proof_denial(request, await request.body())
    except Exception:
        return
    if denial is None:
        current_model_limits.set(ADMIN_LIMITS)


class ModelToolLimitsMiddleware:
    """Isolate request rows until the ASGI response (including SSE) finishes."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        token = current_model_limits.set(MEMBER_LIMITS)
        try:
            await self.app(scope, receive, send)
        finally:
            current_model_limits.reset(token)
