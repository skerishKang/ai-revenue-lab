"""Verified product limits for one model request, including the streaming response."""
from contextvars import ContextVar

from starlette.requests import Request
import padiem_ai_core.tier_limits as tier_limits


current_model_limits = ContextVar("model_request_limits", default=tier_limits.MEMBER_LIMITS)
MODEL_PATHS = frozenset({
    "/api/chat", "/api/chat/stream", "/api/orchestration", "/api/orchestration/resume",
    "/api/claw/general", "/api/b66/ai/chat", "/api/b66/ai/conversation",
    "/api/files/capabilities", "/api/byok/detect", "/api/byok/register",
    "/api/chat/custom/credential", "/api/chat/custom/credential/test",
    "/api/chat/custom/models", "/api/b66/quote/interpret",
})


async def run_model_request(app, scope, receive, send):
    if scope["path"] not in MODEL_PATHS:
        return await app(scope, receive, send)

    from .auth_routes import current_user_id
    from .member_grade_access import verified_pc_tool_limits

    request = Request(scope)
    try:
        uid = current_user_id(request)
        row = tier_limits.for_pc_limits(await verified_pc_tool_limits(request, uid))
    except Exception:
        row = tier_limits.MEMBER_LIMITS
    token = current_model_limits.set(row)
    try:
        return await app(scope, receive, send)
    finally:
        current_model_limits.reset(token)
