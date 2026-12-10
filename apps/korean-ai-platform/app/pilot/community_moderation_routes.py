"""#2351 POST-only community_moderation window for the authenticated lovetree app."""
from __future__ import annotations

import hmac
import json
import logging
import os
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route, Router

from .community_moderation import (
    ModerationModel,
    ModerationRequestError,
    ModerationService,
    validate_moderation_input,
)
from .community_moderation_runtime import (
    MODERATION_CLIENT_KEY_ENV,
    D1ModerationStore,
    FormalFreeModerationClient,
)

logger = logging.getLogger("korean-ai-platform.pilot.community-moderation")

COMMUNITY_MODERATION_PATH = "/v1/tasks/community_moderation"
COMMUNITY_MODERATION_APP_ID_HEADER = "x-padiem-app-id"
COMMUNITY_MODERATION_APP_KEY_HEADER = "x-padiem-app-key"
COMMUNITY_MODERATION_BODY_MAX_BYTES = 32768  # tier-limit-keep: 1 request/secret probing bound, not usage
_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def _error(code: str, message: str, status: int) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}},
                        status_code=status, headers=_HEADERS)


async def _secret(binding_name: str) -> str:
    """Resolve one Workers secret per request; local fallback only sees real env."""
    from .worker_env import load_request_secret, scoped_secret

    await load_request_secret(binding_name)
    scoped = scoped_secret(binding_name)
    if scoped is not None:
        return scoped
    return os.environ.get(binding_name, "")


async def _read_json(request: Request) -> Any:
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > COMMUNITY_MODERATION_BODY_MAX_BYTES:
        raise ModerationRequestError("request too large", field="request", reason="too_many")
    payload = bytearray()
    async for chunk in request.stream():
        payload.extend(chunk)
        if len(payload) > COMMUNITY_MODERATION_BODY_MAX_BYTES:
            raise ModerationRequestError("request too large", field="request", reason="too_many")
    try:
        return json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise ModerationRequestError("request is not JSON") from None


def _service(request: Request) -> ModerationService:
    service = getattr(request.app.state, "community_moderation_service", None)
    if service is None:
        model_client = FormalFreeModerationClient()
        # The existing request-scoped D1 binding is shared across isolates.
        # Missing storage fails closed inside reserve without provider spend.
        ledger = D1ModerationStore()
        service = ModerationService(
            ModerationModel(model_client.complete, rank_source=model_client),
            ledger,
        )
        request.app.state.community_moderation_service = service
    return service


async def community_moderation(request: Request) -> JSONResponse:
    secret = await _secret(MODERATION_CLIENT_KEY_ENV)
    if not secret:
        # The caller contract knows only ok/unavailable/limited, 400 and 401;
        # an unconfigured window answers unavailable and spends nothing.
        return JSONResponse({"status": "unavailable"}, headers=_HEADERS)
    app_id = request.headers.get(COMMUNITY_MODERATION_APP_ID_HEADER, "")
    presented = request.headers.get(COMMUNITY_MODERATION_APP_KEY_HEADER, "")
    if app_id != "lovetree" or not hmac.compare_digest(presented, secret):
        return _error("lovetree_app_unauthorized", "앱 인증이 필요합니다.", 401)
    try:
        body = validate_moderation_input(await _read_json(request))
    except ModerationRequestError as exc:
        if exc.field is not None:
            return JSONResponse(
                {"error": {
                    "code": "lovetree_request_invalid",
                    "message": "입력 형식이 올바르지 않습니다.",
                    "details": [{"field": exc.field, "reason": exc.reason or "invalid"}],
                }},
                status_code=400, headers=_HEADERS,
            )
        return _error("lovetree_request_invalid", "입력 형식이 올바르지 않습니다.", 400)
    service = _service(request)
    try:
        answer = await service.moderate(body)
    except Exception:
        logger.warning("community_moderation_unhandled")
        return JSONResponse({"status": "unavailable"}, headers=_HEADERS)
    return JSONResponse(answer, headers=_HEADERS)


router = Router([Route(COMMUNITY_MODERATION_PATH, community_moderation, methods=["POST"])])
