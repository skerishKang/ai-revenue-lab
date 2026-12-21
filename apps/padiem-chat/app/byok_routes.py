"""PADIEM Custom (BYOK) credential management over the canonical product session.

Routes only expose credential metadata. The raw provider key is accepted once,
sealed server-side, and never returned to the browser or written to logs.
Provider model lists and the connection test are real server-side calls made
with the owner's stored key; they never generate a paid completion.
"""
from __future__ import annotations

import json
import logging

from starlette.requests import Request
from starlette.responses import JSONResponse

from .auth_routes import auth_ready, current_user_id
from .bounded_request_body import RequestBodyTooLarge, read_bounded_request_body
from .byok_audit import record_credential_event
from .byok_client import CustomProviderError, byok_provider_candidate, request_custom_client
from .byok_credentials import (
    BYOK_MASK_VISIBLE_CHARS,
    CUSTOM_PROVIDERS,
    CustomEndpointStorageUnavailable,
    mask_custom_key,
    validate_custom_api_key,
    validate_custom_model_id,
)
from .byok_endpoint import CustomEndpointError, normalize_custom_endpoint
from .byok_probe_limit import ProbeRateLimited, ProbeRateLimiter
from .platform_admin_authority import platform_authority_for
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

MAX_CUSTOM_CREDENTIAL_BODY_BYTES = 4096
HEADERS = {
    "Cache-Control": "no-store, max-age=0",
    "Pragma": "no-cache",
    "X-Content-Type-Options": "nosniff",
}


def _error(code: str, message: str, status_code: int) -> JSONResponse:
    return JSONResponse(
        {"ok": False, "error": {"code": code, "message": message}},
        status_code=status_code,
        headers=HEADERS,
    )


async def _enforce_probe_limit(request: Request, uid: str) -> JSONResponse | None:
    limiter = getattr(request.app.state, "byok_probe_limiter", None)
    if limiter is None:
        store = getattr(request.app.state, "history_store", None)
        if store is None:
            return _error("byok_probe_rate_limited", "잠시 뒤 다시 시도해 주세요.", 429)
        limiter = ProbeRateLimiter(store.db)
    try:
        await limiter.check_and_record(uid)
    except ProbeRateLimited:
        return _error("byok_probe_rate_limited", "잠시 뒤 다시 시도해 주세요.", 429)
    return None


async def _owner(request: Request) -> str | None:
    uid = current_user_id(request) if auth_ready(request) else None
    store = getattr(request.app.state, "history_store", None)
    if not uid or store is None:
        return None
    try:
        return uid if await store.get_user(uid) is not None else None
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="byok_routes", stage="owner", exc=exc)
        return None


def _store(request: Request):
    return getattr(request.app.state, "custom_credential_store", None)


async def _audit(request: Request, uid: str, provider: str, action: str, result: str,
                 scope: str | None = None, tier: str | None = None):
    """#9346: only register/delete/verify + success/failure, never key material.

    #9864 PR2: the closed scope/tier vocabularies ride along when present.
    #9911: ``restore``/``purge`` arrive here as the trash step and are written
    as their parent action plus ``trash_action`` (see ``app.byok_audit``).
    """
    store = _store(request)
    db = getattr(store, "db", None)
    if db is None:
        history = getattr(request.app.state, "history_store", None)
        db = getattr(history, "db", None)
    await record_credential_event(
        db, user_id=uid, provider_id=provider, action=action, result=result,
        scope=scope, tier=tier,
    )


KEY_REGISTRATION_SCOPES = frozenset({"self", "shared", "tier"})
KEY_REGISTRATION_PRIVILEGED_SCOPES = frozenset({"shared", "tier"})
KEY_TIERS = ("free", "plus", "pro", "max")


async def is_key_scope_admin(request: Request, uid: str | None) -> bool:
    if not uid:
        return False
    try:
        return await platform_authority_for(request).is_global_model_admin(user_id=uid) is True
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="byok_routes", stage="key_scope_admin", exc=exc)
        return False


async def _key_scope_gate(request: Request, uid: str, raw: dict, *, provider: str | None, action: str):
    """#9864: resolve (scope, tier) or refuse before any provider probe.

    A member may only register their own key (``self``). ``shared``/``tier``
    are re-checked against the platform admin authority here on the server,
    even when the browser card only ever offers ``self`` to a member. An
    administrator passes the gate and the caller runs the PR2 lane
    (``chat_key_admin_register``) instead of the member BYOK save; a member
    forced request is refused before anything is probed or stored.
    Returns ``(scope, tier, None)`` to proceed or ``(None, None, response)``.
    """
    scope = raw.get("scope", "self") if isinstance(raw, dict) else "self"
    if not isinstance(scope, str) or scope not in KEY_REGISTRATION_SCOPES:
        return None, None, _error("key_registration_scope_invalid", "쓰는 범위를 확인해 주세요.", 422)
    tier = raw.get("tier") if isinstance(raw, dict) else None
    if scope == "self":
        if tier is not None:
            return None, None, _error("key_registration_tier_invalid", "등급은 등급별 범위에서만 고를 수 있습니다.", 422)
        return "self", None, None
    if not await is_key_scope_admin(request, uid):
        if provider:
            await _audit(request, uid, provider, action, "failure", scope=scope,
                         tier=tier if tier in KEY_TIERS else None)
        return None, None, _error(
            "key_registration_scope_forbidden",
            "공용·등급별 키 등록은 관리자만 할 수 있습니다.",
            403,
        )
    if scope == "tier":
        if not isinstance(tier, str) or tier not in KEY_TIERS:
            return None, None, _error("key_registration_tier_invalid", "등급을 확인해 주세요.", 422)
    elif tier is not None:
        return None, None, _error("key_registration_tier_invalid", "공용 범위에서는 등급을 고르지 않습니다.", 422)
    return scope, tier, None


def _provider_options() -> list[dict[str, object]]:
    return [
        {
            "provider": spec.provider_id,
            "display_name": spec.display_name,
            "model": spec.model_id,
            "models": list(spec.models),
            "default_endpoint": spec.base_origin,
            "supports_custom_endpoint": True,
            "supports_model_listing": spec.models_path is not None,
            "supports_connection_test": spec.models_path is not None,
            "manual_model": spec.allowed_models is None,
        }
        for spec in CUSTOM_PROVIDERS.values()
    ]


def _unavailable() -> JSONResponse:
    return _error(
        "custom_provider_unavailable",
        "PADIEM Custom을 현재 사용할 수 없습니다.",
        503,
    )


def _provider_error(exc: CustomProviderError) -> JSONResponse:
    return _error(exc.code, exc.user_message, exc.status_code)


async def _read_json_object(request: Request) -> dict | None | JSONResponse:
    try:
        body = await read_bounded_request_body(
            request, max_bytes=MAX_CUSTOM_CREDENTIAL_BODY_BYTES
        )
        raw = json.loads(body.decode("utf-8"))
    except RequestBodyTooLarge:
        return _error("request_too_large", "요청이 너무 큽니다.", 413)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _error(
            "custom_credential_request_invalid",
            "요청 형식이 올바르지 않습니다.",
            422,
        )
    if not isinstance(raw, dict):
        return _error(
            "custom_credential_request_invalid",
            "요청 형식이 올바르지 않습니다.",
            422,
        )
    return raw


async def custom_credential_status(request: Request):
    uid = await _owner(request)
    if not uid:
        return _error("authentication_required", "로그인이 필요합니다.", 401)
    store = _store(request)
    if store is None:
        return _unavailable()
    try:
        credentials = await store.status(uid)
        trashed = await store.trashed_status(uid)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="byok_routes", stage="custom_credential_status", exc=exc)
        return _error(
            "custom_credential_unavailable",
            "PADIEM Custom 자격증명을 확인할 수 없습니다.",
            503,
        )
    scope_options = ["self", "shared", "tier"] if await is_key_scope_admin(request, uid) else ["self"]
    return JSONResponse(
        {"ok": True, "credentials": credentials, "trashed_credentials": trashed,
         "providers": _provider_options(),
         "key_scope_options": scope_options, "key_registration_tiers": list(KEY_TIERS),
         **({"byok_engine_enabled": True} if getattr(getattr(request.app.state, "settings", None), "byok_via_b14", False) else {})},
        headers=HEADERS,
    )


async def custom_credential_save(request: Request):
    uid = await _owner(request)
    if not uid:
        return _error("authentication_required", "로그인이 필요합니다.", 401)
    store = _store(request)
    if store is None:
        return _unavailable()
    if request.query_params:
        return _error(
            "custom_credential_request_invalid",
            "요청 형식이 올바르지 않습니다.",
            400,
        )
    raw = await _read_json_object(request)
    if isinstance(raw, JSONResponse):
        return raw
    if set(raw) not in (
        {"provider", "api_key"},
        {"provider", "api_key", "endpoint"},
        {"provider", "api_key", "scope"},
        {"provider", "api_key", "endpoint", "scope"},
        {"provider", "api_key", "scope", "tier"},
        {"provider", "api_key", "endpoint", "scope", "tier"},
    ):
        return _error(
            "custom_credential_request_invalid",
            "요청 형식이 올바르지 않습니다.",
            422,
        )
    provider = raw.get("provider")
    spec = CUSTOM_PROVIDERS.get(provider) if isinstance(provider, str) else None
    if spec is None:
        return _error(
            "custom_provider_unsupported",
            "지원하지 않는 PADIEM Custom 공급사입니다.",
            422,
        )
    scope, tier, scope_denial = await _key_scope_gate(
        request, uid, raw, provider=provider, action="register")
    if scope_denial is not None:
        return scope_denial
    try:
        api_key = validate_custom_api_key(raw.get("api_key"))
    except ValueError as exc:
        return _error("custom_key_invalid", str(exc), 422)
    endpoint_value = raw.get("endpoint") if "endpoint" in raw else None
    try:
        endpoint = normalize_custom_endpoint(
            endpoint_value, default_endpoint=spec.base_origin
        )
    except CustomEndpointError as exc:
        return _error(exc.code, str(exc), 422)
    # 대표 결정: 전문가 PUT도 공급자가 키를 받아들인 뒤에만 저장한다.
    client = await request_custom_client(request, uid)
    if client is None:
        return _unavailable()
    try:
        probed_models = await _probe_candidate_key(client, spec, api_key, endpoint)
    except CustomProviderError as exc:
        await _audit(request, uid, provider, "register", "failure", scope=scope, tier=tier)
        return _provider_error(exc)
    except Exception:
        await _audit(request, uid, provider, "register", "failure", scope=scope, tier=tier)
        return _error(
            "custom_connection_test_failed",
            "PADIEM Custom 연결을 확인하지 못했습니다.",
            502,
        )
    if scope in KEY_REGISTRATION_PRIVILEGED_SCOPES:
        # #9864 PR2: verified once above; B14 stores a slot only after its own
        # in-memory probe passes, and the member BYOK store is never touched.
        from .chat_key_admin_register import register_admin_key

        upstream_model = next(
            (m for m in probed_models if isinstance(m, str) and m), spec.model_id)
        return await register_admin_key(
            request, uid, provider_id=provider, api_key=api_key,
            base_origin=endpoint, upstream_model=upstream_model,
            display_name=spec.display_name, scope=scope, tier=tier,
        )
    try:
        credential = await store.save(
            user_id=uid,
            provider_id=provider,
            api_key=api_key,
            endpoint=endpoint,
        )
    except CustomEndpointStorageUnavailable:
        await _audit(request, uid, provider, "register", "failure", scope=scope, tier=tier)
        return _error(
            "custom_endpoint_storage_unavailable",
            "사용자 지정 API 엔드포인트를 저장할 준비가 되지 않았습니다.",
            503,
        )
    except CustomEndpointError as exc:
        await _audit(request, uid, provider, "register", "failure", scope=scope, tier=tier)
        return _error(exc.code, str(exc), 422)
    except Exception:
        await _audit(request, uid, provider, "register", "failure", scope=scope, tier=tier)
        return _error(
            "custom_credential_save_failed",
            "PADIEM Custom 자격증명을 저장하지 못했습니다.",
            503,
        )
    await _audit(request, uid, provider, "register", "success", scope=scope, tier=tier)
    return JSONResponse({"ok": True, "credential": credential, "scope": "self"}, headers=HEADERS)


async def custom_credential_delete(request: Request):
    uid = await _owner(request)
    if not uid:
        return _error("authentication_required", "로그인이 필요합니다.", 401)
    store = _store(request)
    if store is None:
        return _unavailable()
    if request.headers.get("content-length") not in (None, "", "0"):
        return _error(
            "custom_credential_request_invalid",
            "요청 형식이 올바르지 않습니다.",
            400,
        )
    if set(request.query_params.keys()) != {"provider"}:
        return _error(
            "custom_credential_request_invalid",
            "요청 형식이 올바르지 않습니다.",
            400,
        )
    provider = request.query_params.get("provider")
    if provider not in CUSTOM_PROVIDERS:
        return _error(
            "custom_provider_unsupported",
            "지원하지 않는 PADIEM Custom 공급사입니다.",
            422,
        )
    try:
        deleted = await store.delete(uid, provider)
    except Exception:
        await _audit(request, uid, provider, "delete", "failure")
        return _error(
            "custom_credential_delete_failed",
            "PADIEM Custom 자격증명을 삭제하지 못했습니다.",
            503,
        )
    await _audit(request, uid, provider, "delete", "success")
    return JSONResponse(
        {"ok": True, "deleted": bool(deleted), "provider": provider},
        headers=HEADERS,
    )


async def _trash_action(request: Request, action: str):
    uid = await _owner(request)
    if not uid:
        return _error("authentication_required", "로그인이 필요합니다.", 401)
    store = _store(request)
    if store is None:
        return _unavailable()
    if set(request.query_params.keys()) != {"provider"}:
        return _error(
            "custom_credential_request_invalid",
            "요청 형식이 올바르지 않습니다.",
            400,
        )
    provider = request.query_params.get("provider")
    if provider not in CUSTOM_PROVIDERS:
        return _error(
            "custom_provider_unsupported",
            "지원하지 않는 PADIEM Custom 공급사입니다.",
            422,
        )
    try:
        done = await getattr(store, action)(uid, provider)
    except Exception:
        await _audit(request, uid, provider, action, "failure")
        return _error(
            f"custom_credential_{action}_failed",
            "PADIEM Custom 자격증명을 처리하지 못했습니다.",
            503,
        )
    await _audit(request, uid, provider, action, "success")
    return JSONResponse(
        {"ok": True, action: bool(done), "provider": provider},
        headers=HEADERS,
    )


async def custom_credential_restore(request: Request):
    return await _trash_action(request, "restore")


async def custom_credential_permanent_delete(request: Request):
    return await _trash_action(request, "purge")


async def custom_provider_models(request: Request):
    uid = await _owner(request)
    if not uid:
        return _error("authentication_required", "로그인이 필요합니다.", 401)
    store = _store(request)
    client = await request_custom_client(request, uid)
    if store is None or client is None:
        return _unavailable()
    if set(request.query_params.keys()) != {"provider"}:
        return _error(
            "custom_credential_request_invalid",
            "요청 형식이 올바르지 않습니다.",
            400,
        )
    provider = request.query_params.get("provider")
    spec = CUSTOM_PROVIDERS.get(provider) if isinstance(provider, str) else None
    if spec is None:
        return _error(
            "custom_provider_unsupported",
            "지원하지 않는 PADIEM Custom 공급사입니다.",
            422,
        )
    if spec.models_path is None:
        return JSONResponse(
            {
                "ok": True,
                "provider": provider,
                "models": list(spec.models),
                "source": "registry",
            },
            headers=HEADERS,
        )
    try:
        credential = await store.credential(uid, provider)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="byok_routes", stage="custom_provider_models_credential", exc=exc)
        return _error(
            "custom_credential_unavailable",
            "PADIEM Custom 자격증명을 확인할 수 없습니다.",
            503,
        )
    if credential is None:
        return _error(
            "custom_credential_required",
            "PADIEM Custom API 키를 먼저 등록해 주세요.",
            409,
        )
    api_key, endpoint = credential
    try:
        listed = await client.list_models(
            provider_id=provider, api_key=api_key, endpoint=endpoint
        )
    except CustomProviderError as exc:
        return _provider_error(exc)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="byok_routes", stage="custom_provider_models", exc=exc)
        return _error(
            "custom_model_list_failed",
            "공급사 모델 목록을 확인하지 못했습니다.",
            502,
        )
    return JSONResponse(
        {
            "ok": True,
            "provider": provider,
            "models": listed["models"],
            "source": listed["source"],
        },
        headers=HEADERS,
    )


async def custom_credential_test(request: Request):
    uid = await _owner(request)
    if not uid:
        return _error("authentication_required", "로그인이 필요합니다.", 401)
    limited = await _enforce_probe_limit(request, uid)
    if limited is not None:
        return limited
    store = _store(request)
    client = await request_custom_client(request, uid)
    if store is None or client is None:
        return _unavailable()
    if set(request.query_params.keys()) != {"provider"}:
        return _error(
            "custom_credential_request_invalid",
            "요청 형식이 올바르지 않습니다.",
            400,
        )
    provider = request.query_params.get("provider")
    spec = CUSTOM_PROVIDERS.get(provider) if isinstance(provider, str) else None
    if spec is None:
        return _error(
            "custom_provider_unsupported",
            "지원하지 않는 PADIEM Custom 공급사입니다.",
            422,
        )
    if spec.models_path is None:
        return _error(
            "custom_connection_test_unsupported",
            "이 공급사는 연결 테스트를 지원하지 않습니다.",
            422,
        )
    try:
        credential = await store.credential(uid, provider)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="byok_routes", stage="custom_credential_test_credential", exc=exc)
        return _error(
            "custom_credential_unavailable",
            "PADIEM Custom 자격증명을 확인할 수 없습니다.",
            503,
        )
    if credential is None:
        return _error(
            "custom_credential_required",
            "PADIEM Custom API 키를 먼저 등록해 주세요.",
            409,
        )
    api_key, endpoint = credential
    try:
        checked = await client.test_connection(
            provider_id=provider, api_key=api_key, endpoint=endpoint
        )
    except CustomProviderError as exc:
        return _provider_error(exc)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="byok_routes", stage="custom_credential_test", exc=exc)
        return _error(
            "custom_connection_test_failed",
            "PADIEM Custom 연결을 확인하지 못했습니다.",
            502,
        )
    return JSONResponse(
        {
            "ok": True,
            "provider": provider,
            "models_count": checked["models_count"],
            "source": checked["source"],
        },
        headers=HEADERS,
    )


async def _probe_candidate_key(client, spec, api_key: str, endpoint: str):
    """#9346: one bounded provider check; a failure cannot reach storage."""
    if spec.models_path is None and not spec.models:
        raise CustomProviderError(
            422,
            "custom_key_verification_unsupported",
            "이 공급사는 저장 전 키 검증을 지원하지 않습니다.",
        )
    from .byok_client import _probe_byok

    return await _probe_byok(client, spec, api_key, endpoint)


async def custom_credential_verify(request: Request):
    """#9346: one lightweight upstream check for a candidate key, never a save.

    The response carries only masked edges of the key. Failure messages reuse
    the existing sanitized provider-error vocabulary, which never embeds the
    key or the upstream body.
    """
    uid = await _owner(request)
    if not uid:
        return _error("authentication_required", "로그인이 필요합니다.", 401)
    limited = await _enforce_probe_limit(request, uid)
    if limited is not None:
        return limited
    client = await request_custom_client(request, uid)
    if client is None:
        return _unavailable()
    if request.query_params:
        return _error(
            "custom_credential_request_invalid", "요청 형식이 올바르지 않습니다.", 400
        )
    raw = await _read_json_object(request)
    if isinstance(raw, JSONResponse):
        return raw
    if set(raw) not in (
        {"provider", "api_key"},
        {"provider", "api_key", "endpoint"},
        {"provider", "api_key", "scope"},
        {"provider", "api_key", "endpoint", "scope"},
        {"provider", "api_key", "scope", "tier"},
        {"provider", "api_key", "endpoint", "scope", "tier"},
    ):
        return _error(
            "custom_credential_request_invalid", "요청 형식이 올바르지 않습니다.", 422
        )
    provider = raw.get("provider")
    spec = CUSTOM_PROVIDERS.get(provider) if isinstance(provider, str) else None
    if spec is None:
        return _error(
            "custom_provider_unsupported", "지원하지 않는 PADIEM Custom 공급사입니다.", 422
        )
    scope, tier, scope_denial = await _key_scope_gate(
        request, uid, raw, provider=provider, action="verify")
    if scope_denial is not None:
        return scope_denial
    try:
        api_key = validate_custom_api_key(raw.get("api_key"))
    except ValueError as exc:
        return _error("custom_key_invalid", str(exc), 422)
    try:
        endpoint = normalize_custom_endpoint(
            raw.get("endpoint") if "endpoint" in raw else None,
            default_endpoint=spec.base_origin,
        )
    except CustomEndpointError as exc:
        return _error(exc.code, str(exc), 422)
    try:
        models = await _probe_candidate_key(client, spec, api_key, endpoint)
    except CustomProviderError as exc:
        await _audit(request, uid, provider, "verify", "failure", scope=scope, tier=tier)
        return _provider_error(exc)
    except Exception:
        await _audit(request, uid, provider, "verify", "failure", scope=scope, tier=tier)
        return _error(
            "custom_connection_test_failed",
            "PADIEM Custom 연결을 확인하지 못했습니다.",
            502,
        )
    # #9346 2단계: the single probe already fetched the candidate key's model
    # list. Return that same list (validated, key-free) so the member can
    # choose a model on the same screen before saving. The saved-credential
    # models API cannot serve this step: it requires a stored key.
    verified_models: list[str] = []
    for model in models:
        if not isinstance(model, str) or api_key in model or model in verified_models:
            continue
        try:
            verified_models.append(validate_custom_model_id(model))
        except ValueError:
            continue
    await _audit(request, uid, provider, "verify", "success", scope=scope, tier=tier)
    return JSONResponse(
        {
            "ok": True,
            "verified": True,
            "provider": provider,
            "endpoint": endpoint,
            "endpoint_is_default": endpoint == spec.base_origin,
            "key_first4": api_key[:BYOK_MASK_VISIBLE_CHARS],
            "key_last4": api_key[-BYOK_MASK_VISIBLE_CHARS:],
            "key_masked": mask_custom_key(
                api_key[:BYOK_MASK_VISIBLE_CHARS],
                api_key[-BYOK_MASK_VISIBLE_CHARS:],
            ),
            "models_count": len(verified_models),
            "models": verified_models,
            "scope": scope,
            **({"tier": tier} if tier else {}),
        },
        headers=HEADERS,
    )


async def _detect_request(request, *, register=False):
    uid = await _owner(request)
    if not uid:
        return _error("authentication_required", "로그인이 필요합니다.", 401)
    limited = await _enforce_probe_limit(request, uid)
    if limited is not None:
        return limited
    if request.query_params:
        return _error("custom_credential_request_invalid", "요청 형식이 올바르지 않습니다.", 422)
    client, store = await request_custom_client(request, uid), _store(request)
    if client is None or (register and store is None):
        return _unavailable()
    raw = await _read_json_object(request)
    if isinstance(raw, JSONResponse):
        return raw
    allowed = {"key", "base_url", "provider", "model", "scope", "tier"} if register else {"key", "base_url", "scope", "tier"}
    if "key" not in raw or set(raw) - allowed:
        return _error("custom_credential_request_invalid", "요청 형식이 올바르지 않습니다.", 422)
    try:
        key = validate_custom_api_key(raw.get("key"))
    except ValueError:
        return _error("custom_key_invalid", "키 형식을 확인하거나 고급 입력을 이용해 주세요.", 422)
    scope, tier, scope_denial = await _key_scope_gate(
        request, uid, raw,
        provider=byok_provider_candidate(key),
        action="register" if register else "verify",
    )
    if scope_denial is not None:
        return scope_denial
    from .byok_client import detect_byok
    # Registration re-verifies the result instead of trusting a browser's
    # verified flag, endpoint, provider or model. No temporary key store.
    result = await detect_byok(client, key=key, base_url=raw.get("base_url"))
    if not register:
        return JSONResponse(
            {**result, "scope": scope, **({"tier": tier} if tier else {})},
            headers=HEADERS)
    if not result["verified"]:
        if register and isinstance(result.get("provider"), str) and result["provider"]:
            await _audit(request, uid, result["provider"], "register", "failure",
                         scope=scope, tier=tier)
        return JSONResponse({"ok": False, **result}, status_code=422, headers=HEADERS)
    provider = result["provider"]
    model = raw.get("model", result["models"][0])
    if (raw.get("provider", provider) != provider or model not in result["models"]):
        return _error("byok_detection_changed", "공급자·모델을 다시 확인해 주세요.", 409)
    if scope in KEY_REGISTRATION_PRIVILEGED_SCOPES:
        # #9864 PR2: detect verified the key above; B14 re-probes in memory
        # and stores only on PASS. The member BYOK store is never touched.
        from .chat_key_admin_register import register_admin_key

        spec = CUSTOM_PROVIDERS.get(provider)
        return await register_admin_key(
            request, uid, provider_id=provider, api_key=key,
            base_origin=result["endpoint"], upstream_model=model,
            display_name=spec.display_name if spec else None,
            scope=scope, tier=tier,
        )
    try:
        credential = await store.save(user_id=uid, provider_id=provider,
                                       api_key=key, endpoint=result["endpoint"])
    except Exception:
        await _audit(request, uid, provider, "register", "failure", scope=scope, tier=tier)
        return _error("custom_credential_save_failed", "키를 저장하지 못했습니다. 고급 입력을 이용해 주세요.", 503)
    await _audit(request, uid, provider, "register", "success", scope=scope, tier=tier)
    return JSONResponse({"ok": True, "credential": credential, "scope": "self",
        "selection": {"provider": provider, "model": model}, **result}, headers=HEADERS)


async def byok_detect(request):
    return await _detect_request(request)


async def byok_register(request):
    return await _detect_request(request, register=True)
