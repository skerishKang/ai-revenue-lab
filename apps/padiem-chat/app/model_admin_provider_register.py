"""Owner one-step Provider registration: ask the scope, then one server call (#9346).

The model console asks every time whether a key is the company's or the
administrator's own; there is no default, and a request without one of the two
scopes is refused before anything is read further or sent anywhere.

* company: the body (without the scope) is relayed to B14's provider-register
  over the console's existing caller-proof lane. B14 tries the key while it is
  only in memory and stores it in a new credential slot only after that call
  passed. The answer comes back through the console's response scrubber.
* personal: the existing BYOK detector tries the key against the given address
  and the existing sealed store keeps it for this administrator's account only.

Both branches reuse the console's authority (global model admin plus a login
from the last five minutes, because a key is written), and no answer carries the
key value.
"""

from __future__ import annotations

import json
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse

from .auth_routes import current_user_id
from .b14_model_ops_source import MAX_REQUEST_BYTES, PROVIDER_REGISTER_PATH, ModelOpsUnavailable
from .bounded_request_body import RequestBodyTooLarge, read_bounded_request_body
from .byok_client import detect_byok, request_custom_client
from .byok_credentials import validate_custom_api_key
from .central_model_control_routes import _catalog_limits, _central_admin, _error
from .model_admin_ext_routes import _NO_STORE, _recent_login, _relay_payload
from .model_admin_source_limits import use_source_limits
import logging
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

PROVIDER_REGISTER_ROUTE = "/api/admin/model-admin/provider-register"
SCOPES = frozenset({"company", "personal"})


async def _company(request: Request, payload: dict[str, Any]) -> JSONResponse:
    source = getattr(request.app.state, "b14_model_ops_source", None)
    call = getattr(source, "call", None)
    if not callable(call):
        return _error(503, "b14_model_ops_unconfigured")
    try:
        with use_source_limits(_catalog_limits(request)):
            status, response = await call(PROVIDER_REGISTER_PATH, {**payload, "actor_id": current_user_id(request)})
    except ModelOpsUnavailable as exc:
        return _error(503 if exc.code.endswith("unconfigured") else 502, exc.code)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="model_admin_provider_register", stage="provider_register_call", exc=exc)
        return _error(502, "b14_model_ops_unavailable")
    return _relay_payload(status, response, path=PROVIDER_REGISTER_PATH)


async def _personal(request: Request, payload: dict[str, Any]) -> JSONResponse:
    uid = current_user_id(request)
    provider = payload.get("provider")
    base_url = provider.get("base_origin") if isinstance(provider, dict) else None
    if not isinstance(base_url, str) or not base_url.strip():
        base_url = None
    try:
        key = validate_custom_api_key(payload.get("api_key"))
    except ValueError:
        return _error(400, "credential_value_invalid")
    store = getattr(request.app.state, "custom_credential_store", None)
    client = await request_custom_client(request, uid) if uid else None
    if not uid or store is None or client is None:
        return _error(503, "personal_byok_unavailable")
    result = await detect_byok(client, key=key, base_url=base_url)
    if not result.get("verified"):
        return JSONResponse({
            "ok": True, "scope": "personal", "registered": False,
            "test": {"status": "BLOCKED", "stage": "detect", "reason": str(result.get("reason") or "")},
        }, headers=_NO_STORE)
    try:
        saved = await store.save(user_id=uid, provider_id=result["provider"],
                                 api_key=key, endpoint=result.get("endpoint"))
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="model_admin_provider_register", stage="personal_byok_save", exc=exc)
        return _error(503, "personal_byok_save_failed")
    return JSONResponse({
        "ok": True, "scope": "personal", "registered": True,
        "provider_id": saved.get("provider"), "last4": saved.get("key_last4"),
        "endpoint": saved.get("endpoint"), "models_count": len(result.get("models") or []),
        "test": {"status": "PASS", "stage": "detect", "reason": str(result.get("reason") or "")},
    }, headers=_NO_STORE)


async def model_admin_provider_register(request: Request) -> JSONResponse:
    denied = await _central_admin(request)
    if denied is not None:
        return denied
    if not _recent_login(request):
        return _error(403, "reauth_required")
    try:
        raw = await read_bounded_request_body(request, max_bytes=MAX_REQUEST_BYTES)
    except RequestBodyTooLarge:
        return _error(413, "request_body_too_large")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return _error(400, "request_body_invalid")
    if not isinstance(payload, dict):
        return _error(400, "request_body_invalid")
    scope = payload.pop("scope", None)
    if not isinstance(scope, str) or scope not in SCOPES:
        return _error(400, "register_scope_required")
    if scope == "personal":
        return await _personal(request, payload)
    return await _company(request, payload)
