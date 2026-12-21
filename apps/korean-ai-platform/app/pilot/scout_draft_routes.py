"""#9586 POST-only scout_draft window for the authenticated lovetree app."""
from __future__ import annotations

import hmac
import json
import os
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route, Router

from .call_ledger_store import ledger_binding
from .scout_draft import (
    InMemoryScoutCache,
    InMemoryScoutLedger,
    ScoutDraftService,
    ScoutModel,
    ScoutRequestError,
)
from .scout_draft_runtime import (
    SCOUT_CLIENT_KEY_ENV,
    SCOUT_STORE_PATH_ENV,
    D1ScoutReuseStore,
    FormalFreeScoutClient,
    SqliteScoutStore,
)
import logging
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

SCOUT_DRAFT_PATH = "/v1/tasks/scout_draft"
SCOUT_APP_ID_HEADER = "x-padiem-app-id"
SCOUT_APP_KEY_HEADER = "x-padiem-app-key"
SCOUT_REQUEST_BODY_MAX_BYTES = 32768  # tier-limit-keep: 1 request/secret probing bound, not usage
_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def _error(code: str, message: str, status: int,
           details: dict[str, str] | None = None) -> JSONResponse:
    error: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        error["details"] = details
    return JSONResponse({"error": error}, status_code=status, headers=_HEADERS)


def _request_details(exc: ScoutRequestError) -> dict[str, str]:
    return {"field": exc.field, "reason": exc.reason}


async def _secret(binding_name: str) -> str:
    """Resolve one Workers secret per request; local fallback only sees real env."""
    from .worker_env import load_request_secret, scoped_secret

    await load_request_secret(binding_name)
    scoped = scoped_secret(binding_name)
    if scoped is not None:
        return scoped
    return os.environ.get(binding_name, "")


def _text_setting(binding_name: str) -> str:
    """Non-secret deployment values may pass through the once-applied env."""
    value = os.environ.get(binding_name, "")
    return value if isinstance(value, str) else ""


async def _read_json(request: Request) -> Any:
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > SCOUT_REQUEST_BODY_MAX_BYTES:
        raise ScoutRequestError("request too large", reason="too_many")
    payload = bytearray()
    async for chunk in request.stream():
        payload.extend(chunk)
        if len(payload) > SCOUT_REQUEST_BODY_MAX_BYTES:
            raise ScoutRequestError("request too large", reason="too_many")
    try:
        return json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ScoutRequestError("request is not JSON") from None


async def scout_draft(request: Request) -> JSONResponse:
    secret = await _secret(SCOUT_CLIENT_KEY_ENV)
    if not secret:
        return _error("scout_client_key_unconfigured", "스카우트 초안 창구를 사용할 수 없습니다.", 503)
    app_id = request.headers.get(SCOUT_APP_ID_HEADER, "")
    presented = request.headers.get(SCOUT_APP_KEY_HEADER, "")
    if app_id != "lovetree" or not hmac.compare_digest(presented, secret):
        return _error("scout_app_unauthorized", "앱 인증이 필요합니다.", 401)
    try:
        body = await _read_json(request)
    except ScoutRequestError as exc:
        return _error("scout_request_invalid", "입력 형식이 올바르지 않습니다.", 422,
                      details=_request_details(exc))
    service = getattr(request.app.state, "scout_draft_service", None)
    if service is None:
        model_client = FormalFreeScoutClient()
        store_path = _text_setting(SCOUT_STORE_PATH_ENV).strip()
        if store_path:
            cache = ledger = SqliteScoutStore(store_path)
        elif ledger_binding() is not None:
            # Shared across isolates through the B14 ledger binding; the
            # dedicated-file and in-memory paths above/below stay for
            # deployments without that binding.
            cache, ledger = D1ScoutReuseStore(), InMemoryScoutLedger()
        else:
            cache, ledger = InMemoryScoutCache(), InMemoryScoutLedger()
        service = ScoutDraftService(ScoutModel(model_client.complete), cache, ledger)
        request.app.state.scout_draft_service = service
    try:
        answer = await service.draft(body)
    except ScoutRequestError as exc:
        return _error("scout_request_invalid", "입력 형식이 올바르지 않습니다.", 422,
                      details=_request_details(exc))
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="scout_draft_routes", stage="draft_call", exc=exc)
        return _error("scout_draft_unavailable", "스카우트 초안을 만들 수 없습니다.", 503)
    return JSONResponse(answer, headers=_HEADERS)


router = Router([Route(SCOUT_DRAFT_PATH, scout_draft, methods=["POST"])])
