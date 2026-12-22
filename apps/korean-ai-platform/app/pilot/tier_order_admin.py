"""Owner read, save and revert surface for the grade model order (#10261).

Authentication is the existing server-to-server caller proof, the same one the
other owner-console reads and writes use. The browser never reaches this route
directly: Chat relays one bounded JSON document over the proof it already
signs. No credential value and no account identity is stored or returned.
"""
from __future__ import annotations

import json
import logging
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route, Router

from app.pilot import tier_order_store as store
from app.pilot.service_proof import service_proof_denial
from app.pilot.swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

ORDER_PATH = "/v1/admin/model-order"
REVERT_PATH = "/v1/admin/model-order/revert"
_BODY_AT_MOST = 32 * 1024
_ERROR_MESSAGE = "인증된 서버 간 호출만 사용할 수 있습니다."
_SAVE_KEYS = frozenset({"expected_version", "grades", "actor_id"})
_REVERT_KEYS = frozenset({"expected_version", "history_version", "actor_id"})


def _error(code: str, message: str, *, status: int) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": message}},
        headers={"Cache-Control": "no-store"},
    )


def _ok(payload: dict) -> JSONResponse:
    return JSONResponse(
        status_code=200,
        content={"ok": True, **payload},
        headers={"Cache-Control": "no-store"},
    )


async def _guard(request: Request) -> JSONResponse | None:
    denial = await service_proof_denial(request, await request.body())
    if denial is None:
        return None
    return _error(denial.code, _ERROR_MESSAGE, status=denial.status_code)


async def _json_body(request: Request) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    raw = await request.body()
    if len(raw) > _BODY_AT_MOST:
        return None, _error("model_order_body_too_large", "요청 본문이 너무 큽니다.", status=413)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None, _error("model_order_body_invalid", "요청 본문을 읽지 못했습니다.", status=400)
    if not isinstance(payload, dict):
        return None, _error("model_order_body_invalid", "요청 본문을 읽지 못했습니다.", status=400)
    return payload, None


def _registered() -> dict[str, frozenset[str]]:
    from app.pilot.model_registry_file import read_registry

    return {
        row["id"]: frozenset(row.get("capabilities") or ())
        for row in read_registry()["models"]
    }


def _view() -> dict:
    from app.pilot import tier_fallback

    state = store.read_state(_registered())
    return {
        "version": state["version"],
        "updated_at": state["updated_at"],
        "status": state["status"],
        "reason": state["reason"],
        "stored": state["grades"],
        "effective": tier_fallback.effective_grade_orders(),
        "defaults": tier_fallback.registry_grade_orders(),
        "history": state["history"],
    }


def _store_error(exc: store.TierOrderError) -> JSONResponse:
    code = exc.code
    if code == "model_order_version_conflict":
        status = 409
    elif code == "model_order_history_missing":
        status = 404
    elif code in {"model_order_unreadable", "model_order_write_failed"}:
        status = 503
    else:
        status = 400
    return _error(code, exc.message, status=status)


async def model_order_get(request: Request):
    guard = await _guard(request)
    if guard is not None:
        return guard
    try:
        return _ok(_view())
    except Exception as exc:
        log_swallowed_failure(_LOG, event="tier_order_admin", stage="order_read", exc=exc)
        return _error("model_order_unavailable", "모델 순서를 읽지 못했습니다.", status=503)


async def model_order_save(request: Request):
    guard = await _guard(request)
    if guard is not None:
        return guard
    payload, invalid = await _json_body(request)
    if invalid is not None:
        return invalid
    if set(payload) - _SAVE_KEYS or "expected_version" not in payload or "grades" not in payload:
        return _error("model_order_body_invalid", "요청 본문을 확인해 주세요.", status=400)
    try:
        store.save_grades(
            payload["grades"], expected_version=payload["expected_version"],
            registered=_registered(),
        )
        return _ok(_view())
    except store.TierOrderError as exc:
        return _store_error(exc)
    except Exception as exc:
        log_swallowed_failure(_LOG, event="tier_order_admin", stage="order_save", exc=exc)
        return _error("model_order_write_failed", "순서를 저장하지 못했습니다.", status=503)


async def model_order_revert(request: Request):
    guard = await _guard(request)
    if guard is not None:
        return guard
    payload, invalid = await _json_body(request)
    if invalid is not None:
        return invalid
    if (set(payload) - _REVERT_KEYS
            or "expected_version" not in payload or "history_version" not in payload):
        return _error("model_order_body_invalid", "요청 본문을 확인해 주세요.", status=400)
    try:
        store.revert_grades(
            expected_version=payload["expected_version"],
            history_version=payload["history_version"],
            registered=_registered(),
        )
        return _ok(_view())
    except store.TierOrderError as exc:
        return _store_error(exc)
    except Exception as exc:
        log_swallowed_failure(_LOG, event="tier_order_admin", stage="order_revert", exc=exc)
        return _error("model_order_write_failed", "순서를 되돌리지 못했습니다.", status=503)


router = Router(
    routes=[
        Route(ORDER_PATH, model_order_get, methods=["GET"]),
        Route(ORDER_PATH, model_order_save, methods=["POST"]),
        Route(REVERT_PATH, model_order_revert, methods=["POST"]),
    ]
)
