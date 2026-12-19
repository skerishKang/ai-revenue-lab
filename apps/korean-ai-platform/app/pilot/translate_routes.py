"""#9698 POST-only one-shot JSON translate window."""
from __future__ import annotations

import hmac
import json
import os
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route, Router

from .translate import (
    TRANSLATE_DAILY_LIMIT,
    TranslateModel,
    TranslateRequestError,
    TranslateService,
    validate_translate_input,
)
from .translate_runtime import (
    TRANSLATE_CLIENT_KEY_ENV,
    D1TranslateStore,
    FormalFreeTranslateClient,
)

TRANSLATE_PATH = "/v1/tasks/translate"
TRANSLATE_APP_ID_HEADER = "x-padiem-app-id"
TRANSLATE_APP_KEY_HEADER = "x-padiem-app-key"
TRANSLATE_REQUEST_BODY_MAX_BYTES = 65536  # tier-limit-keep: 1 bounded one-post request
_JSON_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def _error(code: str, message: str, status: int) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}},
                        status_code=status, headers=_JSON_HEADERS)


async def _secret(binding_name: str) -> str:
    from .worker_env import load_request_secret, scoped_secret

    await load_request_secret(binding_name)
    scoped = scoped_secret(binding_name)
    if scoped is not None:
        return scoped
    return os.environ.get(binding_name, "")


async def _read_json(request: Request) -> Any:
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > TRANSLATE_REQUEST_BODY_MAX_BYTES:
        raise TranslateRequestError(
            "request too large", details=[("body", "too_large")],
        )
    payload = bytearray()
    async for chunk in request.stream():
        payload.extend(chunk)
        if len(payload) > TRANSLATE_REQUEST_BODY_MAX_BYTES:
            raise TranslateRequestError(
                "request too large", details=[("body", "too_large")],
            )
    try:
        return json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise TranslateRequestError(
            "request is not JSON", details=[("body", "invalid_json")],
        ) from None


def _service(request: Request) -> TranslateService:
    service = getattr(request.app.state, "translate_service", None)
    if service is None:
        model_client = FormalFreeTranslateClient()
        ledger = D1TranslateStore()
        service = TranslateService(
            TranslateModel(model_client.complete, rank_source=model_client),
            ledger,
            daily_limit=TRANSLATE_DAILY_LIMIT,
        )
        request.app.state.translate_service = service
    return service


async def translate(request: Request):
    secret = await _secret(TRANSLATE_CLIENT_KEY_ENV)
    if not secret:
        return _error("translate_client_key_unconfigured", "번역 창구를 사용할 수 없습니다.", 503)
    app_id = request.headers.get(TRANSLATE_APP_ID_HEADER, "")
    presented = request.headers.get(TRANSLATE_APP_KEY_HEADER, "")
    if app_id != "lovetree" or not hmac.compare_digest(presented, secret):
        return _error("translate_app_unauthorized", "앱 인증이 필요합니다.", 401)
    try:
        body = validate_translate_input(await _read_json(request))
    except TranslateRequestError as exc:
        return JSONResponse(
            {"error": {
                "code": "translate_request_invalid",
                "message": "입력 형식이 올바르지 않습니다.",
                "details": [
                    {"field": field, "reason": reason} for field, reason in exc.details
                ],
            }},
            status_code=400, headers=_JSON_HEADERS,
        )
    answer = await _service(request).translate(body)
    if answer["status"] == "ok":
        payload = {
            "status": "ok",
            "translated_text": answer["translated_text"],
            "detected_lang": answer["detected_lang"],
            "target_lang": answer.get("target_lang", ""),
            "target_lang_name": answer.get("target_lang_name", ""),
        }
    elif answer["status"] == "limited":
        payload = {"status": "limited"}
    else:
        payload = {"status": "unavailable"}
    return JSONResponse(payload, headers=_JSON_HEADERS)


router = Router([Route(TRANSLATE_PATH, translate, methods=["POST"])])
