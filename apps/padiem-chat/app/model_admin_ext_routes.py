"""Authorized browser relay for the private B14 catalog and write-only slots."""

from __future__ import annotations

import json
import re
import time
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse

from .auth import SESSION_COOKIE, decode_session_claims
from .auth_routes import current_user_id
from .b14_model_ops_source import (
    AUDIT_PATH,
    CREDENTIAL_WRITE_PATH,
    MAX_REQUEST_BYTES,
    MODEL_APPLY_PATH,
    MODEL_ORDER_PATH,
    MODEL_ORDER_REVERT_PATH,
    MODEL_RETIRE_PATH,
    PROBE_PATH,
    PROVIDER_REGISTER_PATH,
    PROVIDER_APPLY_PATH,
    REGISTRY_PATH,
    ModelOpsUnavailable,
)
from .bounded_request_body import RequestBodyTooLarge, read_bounded_request_body
from .central_model_control_routes import _catalog_limits, _central_admin, _error
from .model_admin_source_limits import use_source_limits
import logging
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

REGISTRY_ROUTE = "/api/admin/model-admin/registry"
PROBE_ROUTE = "/api/admin/model-admin/model-probe"
MODEL_APPLY_ROUTE = "/api/admin/model-admin/model-apply"
MODEL_RETIRE_ROUTE = "/api/admin/model-admin/model-retire"
PROVIDER_APPLY_ROUTE = "/api/admin/model-admin/provider-apply"
CREDENTIAL_WRITE_ROUTE = "/api/admin/model-admin/credential-write"
AUDIT_ROUTE = "/api/admin/model-admin/audit"
MODEL_ORDER_ROUTE = "/api/admin/model-admin/model-order"
MODEL_ORDER_REVERT_ROUTE = "/api/admin/model-admin/model-order/revert"

REAUTH_WINDOW_SECONDS = 300
MAX_RESPONSE_DEPTH = 8
MAX_RESPONSE_STRING = 4096
_MAX_REASONING_CHOICES = 32  # tier-limit-keep: 1 bounded non-secret enum
_MAX_REASONING_CHOICE_CHARS = 64  # tier-limit-keep: 1 bounded non-secret enum
_SAFE_STATUSES = frozenset({200, 400, 404, 409, 413, 503})
_CODE = re.compile(r"\A[a-z0-9_]{1,64}\Z")
_FORBIDDEN_KEY = re.compile(
    r"\A(?:value|values|secret|secrets|key|keys|token|tokens|raw|raw_body|"
    r"api_key|apikey|credential_value|password)\Z",
    re.IGNORECASE,
)
_NO_STORE = {
    "Cache-Control": "private, no-store, max-age=0",
    "Pragma": "no-cache",
    "X-Content-Type-Options": "nosniff",
}


def _relay_error(status: int, code: str) -> JSONResponse:
    return JSONResponse(
        {"ok": False, "error": {"code": code}},
        status_code=status, headers=_NO_STORE,
    )


class _ScrubError(ValueError):
    pass


def _scrub(value: Any, *, depth: int = 0, path: tuple[str | int, ...] = ()) -> Any:
    """Validate the whole response, allowing only models[].reasoning.values.

    Credential-shaped names remain forbidden everywhere else. The reasoning
    choices exception is restricted to short strings in the installed-model
    schema, not a general relaxation of the response secret-field guard.
    """
    if depth > MAX_RESPONSE_DEPTH:
        raise _ScrubError("too deep")
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        if len(value) > MAX_RESPONSE_STRING:
            raise _ScrubError("string too long")
        return value
    if isinstance(value, list):
        return [
            _scrub(item, depth=depth + 1, path=(*path, index))
            for index, item in enumerate(value)
        ]
    if isinstance(value, dict):
        clean: dict[str, Any] = {}
        for name, item in value.items():
            if not isinstance(name, str):
                raise _ScrubError("secret field")
            if _FORBIDDEN_KEY.fullmatch(name):
                reasoning_choices = (
                    name == "values"
                    and len(path) == 3
                    and path[0] == "models"
                    and isinstance(path[1], int)
                    and path[2] == "reasoning"
                )
                if not reasoning_choices:
                    raise _ScrubError("secret field")
                if (
                    not isinstance(item, list)
                    or len(item) > _MAX_REASONING_CHOICES
                    or any(
                        not isinstance(choice, str)
                        or not choice
                        or len(choice) > _MAX_REASONING_CHOICE_CHARS
                        or re.fullmatch(r"[a-zA-Z0-9_.-]+", choice) is None
                        for choice in item
                    )
                ):
                    raise _ScrubError("invalid reasoning choices")
            clean[name] = _scrub(item, depth=depth + 1, path=(*path, name))
        return clean
    raise _ScrubError("unsupported type")


_PROBE_FAILURES = frozenset({"authentication_failed", "model_not_found", "timeout", "address_error"})
_SENSITIVE_ERRORS = frozenset({
    "b14_model_registry_unavailable", "b14_service_proof_required", "b14_service_proof_unconfigured",
    "credential_backup_failed", "credential_target_too_large", "credential_value_invalid",
    "credential_value_placeholder", "credential_write_failed", "credential_write_store_managed",
    "credential_write_unconfigured", "model_admin_body_invalid", "model_admin_body_too_large",
    "model_id_invalid", "model_disabled", "model_is_retired", "model_not_registered",
    "model_display_name_invalid", "model_visibility_invalid", "model_unexpected_fields",
    "model_audit_failed", "model_provider_mismatch", "model_provider_invalid",
    "model_id_must_start_with_provider_id", "model_upstream_invalid", "model_capabilities_invalid",
    "model_provider_name_invalid", "model_enabled_invalid", "model_context_window_invalid",
    "model_price_invalid", "model_provenance_invalid", "model_source_must_be_https",
    "provider_binding_must_be_empty", "provider_binding_not_a_governed_slot",
    "provider_credential_source_invalid", "provider_enabled_invalid", "provider_fallback_invalid", "provider_format_unsupported",
    "provider_headers_invalid", "provider_hosts_invalid", "provider_id_invalid", "provider_invalid",
    "provider_name_invalid", "provider_not_registered", "provider_origin_invalid",
    "provider_register_unknown_field", "provider_save_failed", "provider_unknown_field",
    "slot_not_governed", "test_model_invalid",
})
_SENSITIVE_PATHS = {PROBE_PATH, CREDENTIAL_WRITE_PATH, PROVIDER_REGISTER_PATH}
_AUDIT_FIELDS = {"at", "actor_id", "action", "result", "model_id", "provider_id", "slot",
                 "slot_number", "enabled", "visible_tiers", "default_candidate", "changed_fields", "tier"}


def _safe_probe(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise _ScrubError("invalid probe")
    status, elapsed = raw.get("status"), raw.get("latency_ms")
    if status not in ("PASS", "BLOCKED") or type(elapsed) is not int or elapsed < 0:
        raise _ScrubError("invalid probe result")
    result = {"status": status, "latency_ms": elapsed}
    if status == "BLOCKED":
        reason = raw.get("reason")
        if not isinstance(reason, str) or reason not in _PROBE_FAILURES:
            raise _ScrubError("invalid probe classification")
        result["reason"] = reason
    return result


def _safe_slot_write(raw: dict) -> dict:
    number, slot = raw.get("slot_number"), raw.get("slot")
    if (type(number) is not int or number < 1 or slot != f"PADIEM_B14_CREDENTIAL_{number:02d}"
            or raw.get("configured") is not True):
        raise _ScrubError("invalid slot status")
    return {"slot_number": number, "slot": slot, "configured": True}


def _safe_result(path: str, raw: dict) -> dict:
    if path == CREDENTIAL_WRITE_PATH:
        return {"ok": True, **_safe_slot_write(raw)}
    if path == PROBE_PATH:
        registered = raw.get("registered")
        if type(registered) is not bool:
            raise _ScrubError("invalid registration status")
        result = {"ok": True, "probe": _safe_probe(raw.get("probe")), "registered": registered}
        if "probe_id" in raw:
            ticket = raw["probe_id"]
            lifetime = raw.get("expires_in")
            if (not isinstance(ticket, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", ticket)
                    or type(lifetime) is not int or lifetime <= 0 or registered
                    or result["probe"]["status"] != "PASS"):
                raise _ScrubError("invalid probe receipt")
            result.update(probe_id=ticket, expires_in=lifetime)
        return result
    if path == PROVIDER_REGISTER_PATH:
        registered = raw.get("registered")
        provider_id = raw.get("provider_id")
        if type(registered) is not bool or not isinstance(provider_id, str):
            raise _ScrubError("invalid provider registration")
        result = {"ok": True, "registered": registered, "provider_id": provider_id,
                  "test": _safe_probe(raw.get("test"))}
        if registered:
            if result["test"]["status"] != "PASS":
                raise _ScrubError("unverified provider")
            result.update(_safe_slot_write(raw))
            fallback = raw.get("fallback")
            if fallback is not None:
                if (
                    not isinstance(fallback, dict)
                    or fallback.get("rank_position") != "last_fallback"
                    or not isinstance(fallback.get("model_id"), str)
                    or not isinstance(fallback.get("tiers"), list)
                    or not fallback["tiers"]
                    or any(not isinstance(tier, str) for tier in fallback["tiers"])
                ):
                    raise _ScrubError("invalid fallback placement")
                result["fallback"] = {
                    "tiers": list(fallback["tiers"]),
                    "model_id": fallback["model_id"],
                    "rank_position": "last_fallback",
                }
        return result
    if path == AUDIT_PATH and isinstance(raw.get("entries"), list):
        return {**raw, "entries": [
            {key: value for key, value in row.items() if key in _AUDIT_FIELDS}
            for row in raw["entries"] if isinstance(row, dict)
        ]}
    if path == REGISTRY_PATH and isinstance(raw.get("slot_usage"), list):
        return {**raw, "slot_usage": [
            {key: value for key, value in row.items() if key in {"slot_number", "providers", "configured"}}
            for row in raw["slot_usage"] if isinstance(row, dict)
        ]}
    return raw


def _relay_payload(status: int, payload: Any, *, path: str) -> JSONResponse:
    if status not in _SAFE_STATUSES:
        return _relay_error(502, "b14_model_ops_invalid_response")
    if not isinstance(payload, dict):
        return _relay_error(502, "b14_model_ops_invalid_response")
    if status == 200:
        if payload.get("ok") is not True:
            return _relay_error(502, "b14_model_ops_invalid_response")
        try:
            body = _safe_result(path, _scrub(payload))
        except _ScrubError:
            return _relay_error(502, "b14_model_ops_invalid_response")
        return JSONResponse(body, status_code=200, headers=_NO_STORE)
    error = payload.get("error")
    code = error.get("code") if isinstance(error, dict) else None
    if (not isinstance(code, str) or _CODE.fullmatch(code) is None
            or (path in _SENSITIVE_PATHS and code not in _SENSITIVE_ERRORS)):
        return _relay_error(502, "b14_model_ops_invalid_response")
    return _relay_error(status, code)


def _recent_login(request: Request) -> bool:
    """Whether this session proved the owner's password in the last five minutes.

    A cookie minted before the ``iat`` claim existed carries no issued time, so
    it can never satisfy a fresh-login requirement: the owner logs in again
    instead of this route assuming the old cookie is recent.
    """
    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        return False
    claims = decode_session_claims(settings, request.cookies.get(SESSION_COOKIE))
    if claims is None or claims.issued_at is None:
        return False
    age = int(time.time()) - claims.issued_at
    return 0 <= age <= REAUTH_WINDOW_SECONDS


async def _dispatch(
    request: Request, path: str, *, method: str, require_recent_login: bool = False,
) -> JSONResponse:
    denied = await _central_admin(request)
    if denied is not None:
        return denied
    if require_recent_login and not _recent_login(request):
        return _error(403, "reauth_required")
    source = getattr(request.app.state, "b14_model_ops_source", None)
    call = getattr(source, "call", None)
    if not callable(call):
        return _error(503, "b14_model_ops_unconfigured")

    payload: dict[str, Any] | None = None
    if method != "GET":
        try:
            raw = await read_bounded_request_body(request, max_bytes=MAX_REQUEST_BYTES)
        except RequestBodyTooLarge:
            return _error(413, "request_body_too_large")
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return _error(400, "request_body_invalid")
        if not isinstance(decoded, dict):
            return _error(400, "request_body_invalid")
        payload = {**decoded, "actor_id": current_user_id(request)}

    before = request.query_params.get("before") if path == AUDIT_PATH else None
    cursor = {"before": before} if before is not None else {}
    try:
        with use_source_limits(_catalog_limits(request)):
            status, response = await call(path, payload, **cursor)
    except ModelOpsUnavailable as exc:
        code = exc.code
        http_status = 503 if code.endswith("unconfigured") else 502
        return _error(http_status, code)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="model_admin_ext_routes", stage="model_admin_dispatch", exc=exc)
        return _error(502, "b14_model_ops_unavailable")
    return _relay_payload(status, response, path=path)


async def model_admin_registry(request: Request):
    return await _dispatch(request, REGISTRY_PATH, method="GET")


async def model_admin_audit(request: Request):
    return await _dispatch(request, AUDIT_PATH, method="GET")


async def model_admin_probe(request: Request):
    return await _dispatch(request, PROBE_PATH, method="POST")


async def model_admin_model_apply(request: Request):
    return await _dispatch(request, MODEL_APPLY_PATH, method="POST")


async def model_admin_model_retire(request: Request):
    return await _dispatch(request, MODEL_RETIRE_PATH, method="POST")


async def model_admin_provider_apply(request: Request):
    return await _dispatch(request, PROVIDER_APPLY_PATH, method="POST")


async def model_admin_credential_write(request: Request):
    return await _dispatch(
        request, CREDENTIAL_WRITE_PATH, method="POST", require_recent_login=True,
    )


async def model_admin_order(request: Request):
    return await _dispatch(request, MODEL_ORDER_PATH, method="GET")


async def model_admin_order_save(request: Request):
    return await _dispatch(request, MODEL_ORDER_PATH, method="POST")


async def model_admin_order_revert(request: Request):
    return await _dispatch(request, MODEL_ORDER_REVERT_PATH, method="POST")


MODEL_ADMIN_ROUTES = (
    (REGISTRY_ROUTE, model_admin_registry, "GET"),
    (AUDIT_ROUTE, model_admin_audit, "GET"),
    (PROBE_ROUTE, model_admin_probe, "POST"),
    (MODEL_APPLY_ROUTE, model_admin_model_apply, "POST"),
    (MODEL_RETIRE_ROUTE, model_admin_model_retire, "POST"),
    (PROVIDER_APPLY_ROUTE, model_admin_provider_apply, "POST"),
    (CREDENTIAL_WRITE_ROUTE, model_admin_credential_write, "POST"),
    (MODEL_ORDER_ROUTE, model_admin_order, "GET"),
    (MODEL_ORDER_ROUTE, model_admin_order_save, "POST"),
    (MODEL_ORDER_REVERT_ROUTE, model_admin_order_revert, "POST"),
)
