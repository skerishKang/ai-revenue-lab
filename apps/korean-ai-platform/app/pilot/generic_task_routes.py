"""#9938 POST-only generic task window."""
from __future__ import annotations

import hmac
import json
import os
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route, Router

from .generic_task import (
    GenericModel,
    GenericRequestError,
    GenericService,
)
from .generic_task_runtime import (
    GENERIC_APP_ID_ENV,
    GENERIC_CLIENT_KEY_ENV,
    D1GenericTaskStore,
    FormalFreeGenericTaskClient,
    generic_body_max_bytes,
)
from .generic_task_stream import open_generic_stream

GENERIC_TASK_PATH = "/v1/tasks/generic"
GENERIC_TASK_APP_ID_HEADER = "x-padiem-app-id"
GENERIC_TASK_APP_KEY_HEADER = "x-padiem-app-key"
_JSON_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def _error(code: str, message: str, status: int,
           attempt_id: int | None = None) -> JSONResponse:
    payload: dict[str, Any] = {"error": {"code": code, "message": message}}
    if attempt_id is not None:
        payload["attempt_id"] = attempt_id
    return JSONResponse(payload, status_code=status, headers=_JSON_HEADERS)


async def _secret(binding_name: str) -> str:
    from .worker_env import load_request_secret, scoped_secret

    await load_request_secret(binding_name)
    scoped = scoped_secret(binding_name)
    if scoped is not None:
        return scoped
    return os.environ.get(binding_name, "")


async def _read_json(request: Request, cap: int) -> Any:
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > cap:
        raise GenericRequestError(
            "request too large", details=[("body", "too_large")],
        )
    payload = bytearray()
    async for chunk in request.stream():
        payload.extend(chunk)
        if len(payload) > cap:
            raise GenericRequestError(
                "request too large", details=[("body", "too_large")],
            )
    try:
        return json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise GenericRequestError(
            "request is not JSON", details=[("body", "invalid_json")],
        ) from None


def _service(request: Request) -> GenericService:
    service = getattr(request.app.state, "generic_task_service", None)
    if service is None:
        model_client = FormalFreeGenericTaskClient()
        ledger = D1GenericTaskStore()
        service = GenericService(
            GenericModel(model_client.complete, rank_source=model_client),
            ledger,
        )
        request.app.state.generic_task_service = service
    return service


async def generic_task(request: Request):
    configured_app_id = os.environ.get(GENERIC_APP_ID_ENV, "").strip()
    secret = await _secret(GENERIC_CLIENT_KEY_ENV) if configured_app_id else ""
    if not configured_app_id or not secret:
        return _error("generic_client_key_unconfigured", "일반 창구를 사용할 수 없습니다.", 503)
    app_id = request.headers.get(GENERIC_TASK_APP_ID_HEADER, "")
    presented = request.headers.get(GENERIC_TASK_APP_KEY_HEADER, "")
    if not hmac.compare_digest(app_id, configured_app_id) \
            or not hmac.compare_digest(presented, secret):
        return _error("generic_app_unauthorized", "앱 인증이 필요합니다.", 401)
    try:
        body = await _read_json(request, generic_body_max_bytes())
        service = _service(request)
        if isinstance(body, dict) and body.get("stream") is True:
            answer = await open_generic_stream(service, body, configured_app_id, request, _JSON_HEADERS)
            if isinstance(answer, Response):
                return answer
        else:
            answer = await service.generate(body, app_id=configured_app_id)
    except GenericRequestError as exc:
        return JSONResponse(
            {"error": {
                "code": "generic_request_invalid",
                "message": "입력 형식이 올바르지 않습니다.",
                "details": [
                    {"field": field, "reason": reason} for field, reason in exc.details
                ],
            }},
            status_code=400, headers=_JSON_HEADERS,
        )
    status = answer["status"]
    if status == "ok":
        payload = {
            "status": "ok",
            "text": answer["text"],
            "rank": answer["rank"],
            "elapsed_ms": answer["elapsed_ms"],
            "attempt_id": answer["attempt_id"],
        }
        if "tool_call" in answer:
            payload.update(tool_call=answer["tool_call"], tools_supported=answer["tools_supported"])
        return JSONResponse(payload, headers=_JSON_HEADERS)
    if status == "limited":
        return JSONResponse(
            {"status": "limited", "attempt_id": answer["attempt_id"]},
            headers=_JSON_HEADERS)
    if status == "format_failure":
        return _error(
            "generic_response_format_failed",
            "응답이 요청한 형식을 갖추지 못했습니다.", 422,
            attempt_id=answer["attempt_id"])
    return _error(
        "generic_model_unavailable",
        "모델이 응답을 만들지 못했습니다.", 502,
        attempt_id=answer["attempt_id"])


router = Router([Route(GENERIC_TASK_PATH, generic_task, methods=["POST"])])
