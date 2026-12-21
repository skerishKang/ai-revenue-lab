"""#9377: AI 고객 전용 키 로그인과 관리자 발급·목록·끊기.

로그인은 `POST /api/auth/persona-key`. 실패는 이유를 구분하지 않고 모두 401, 같은 곳의 반복 실패는
429 (기존 로그인 실패 계량기와 그 한도를 그대로 쓴다). 관리 주소는 기존 관리자 판정을 쓴다.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from starlette.responses import JSONResponse
from starlette.routing import Route

from .auth import SESSION_COOKIE, create_session_token, session_cookie_kwargs
from .auth_abuse import IDENTIFIER_DAILY_FAILURE_LIMIT
from .auth_routes import (CanonicalSessionEstablishmentFailed, _json_body, auth_ready,
                          current_user_id, _write_identity_shadow_after_login,
                          establish_b54_canonical_session_after_persona_key_login)
from .central_model_control_routes import _central_admin
from .email_confirmation import PersonaEmailConfirmationError, confirm_persona_key_email
from .persona_key_store import (KEY_ID_RE, KEY_RE, PersonaKeyError, issue_persona_key,
                                public_row, account_is_admin)
from .swallowed_failure_log import log_swallowed_failure

log = logging.getLogger(__name__)
_NO_STORE = {"Cache-Control": "private, no-store, max-age=0", "Pragma": "no-cache",
             "X-Content-Type-Options": "nosniff"}


def _json(payload, status=200):
    return JSONResponse(payload, status_code=status, headers=dict(_NO_STORE))


def _error(code, status):
    return _json({"ok": False, "error": {"code": code}}, status)


def _store(request):
    return getattr(request.app.state, "persona_key_store", None)


def _audit(request):
    return getattr(request.app.state, "ops_audit_store", None)


async def _failure(request):
    """401 for every failure; 429 once this origin keeps failing."""
    gate = getattr(request.app.state, "auth_abuse_gate", None)
    if gate is not None:
        try:
            ip = (request.headers.get("cf-connecting-ip") or "unavailable").strip()
            window = await gate.record_failure_window(
                identifier="persona-key:" + ip, raw_ip=ip)
        except Exception as exc:
            log_swallowed_failure(
                log, event="persona_key_routes",
                stage="failure_rate_limit", exc=exc)
            return _json({"error": {"code": "auth_storage_error"}}, 503)
        if getattr(window, "reason", None) == "authority_unavailable":
            return _json({"error": {"code": "auth_storage_error"}}, 503)
        if window.identifier_failures > IDENTIFIER_DAILY_FAILURE_LIMIT:
            return _json({"error": {"code": "persona_key_rate_limited"}}, 429)
    return _json({"error": {"code": "persona_key_invalid"}}, 401)


async def persona_key_login(request):
    store = _store(request)
    if store is None or not auth_ready(request):
        return _json({"error": {"code": "auth_unavailable"}}, 503)
    data = await _json_body(request)
    key = data.get("key") if data is not None and set(data) == {"key"} else None
    if not isinstance(key, str) or KEY_RE.fullmatch(key) is None:
        return await _failure(request)
    try:
        row = await store.find_live_by_key(key)
        if row is not None and await account_is_admin(
                getattr(request.app.state, "central_model_admin_authorizer", None), row["user_id"]):
            row = None
    except Exception as exc:
        log_swallowed_failure(
            log, event="persona_key_routes", stage="persona_key_login", exc=exc)
        return _json({"error": {"code": "auth_storage_error"}}, 503)
    if row is None:
        return await _failure(request)
    settings = request.app.state.settings
    now = datetime.now(timezone.utc).replace(microsecond=0)
    expires_at = now + timedelta(seconds=settings.session_max_age_seconds)
    # The key authenticates an existing account, not a new password subject.
    # Reuse the server-stored provider evidence used by that account's normal
    # login. The account id is never a password provider subject (#9377).
    password_username = row.get("password_username")
    provider = "password" if password_username else row.get("auth_provider")
    provider_subject = password_username or row.get("provider_subject")
    if provider not in {"password", "google"} or not isinstance(provider_subject, str) or not provider_subject:
        return _json({"error": {"code": "auth_storage_error"}}, 503)
    try:
        sid = await _write_identity_shadow_after_login(
            request, product_user_id=row["user_id"], provider=provider,
            provider_subject=provider_subject, authenticated_at=now, expires_at=expires_at)
    except CanonicalSessionEstablishmentFailed:
        return _json({"error": {"code": "auth_storage_error"}}, 503)
    except Exception as exc:
        log_swallowed_failure(
            log, event="persona_key_routes",
            stage="persona_key_login_identity_shadow", exc=exc)
        return _json({"error": {"code": "auth_storage_error"}}, 503)
    # #9377: 키로 연 세션도 비밀번호·구글 로그인과 같은 B54 정식 세션을 받는다.
    # B54 실패는 이미 끝난 키 로그인을 실패로 바꾸지 않는다(다른 두 로그인과 같다).
    await establish_b54_canonical_session_after_persona_key_login(
        request, product_user_id=row["user_id"], provider=provider,
        provider_subject=provider_subject)
    token = create_session_token(settings, row["user_id"], canonical_session_id=sid,
                                 persona_key_id=row["id"])
    try:
        await store.touch(row["id"])
    except Exception as exc:
        log_swallowed_failure(
            log, event="persona_key_routes", stage="persona_key_login_touch", exc=exc)
    audit = _audit(request)
    if audit is not None:
        await audit.append(actor_user_id=row["user_id"], action="persona_key_login",
                           target_type="persona_key", target_id=row["id"])
    response = _json({"ok": True,
                      "account": {"display_name": row.get("display_name") or "", "ai_customer": True},
                      "session_expires_at": expires_at.isoformat().replace("+00:00", "Z")})
    response.set_cookie(SESSION_COOKIE, token, **session_cookie_kwargs(settings))
    return response


async def admin_persona_keys_issue(request):
    denied = await _central_admin(request)
    if denied is not None:
        return denied
    store = _store(request)
    if store is None:
        return _error("persona_key_unavailable", 503)
    data = await _json_body(request)
    if data is None or not set(data) <= {"account_id", "label"}:
        return _error("persona_key_invalid_request", 400)
    try:
        row, key = await issue_persona_key(
            store, _audit(request), account_id=data.get("account_id"),
            actor=current_user_id(request), label=data.get("label", ""),
            admin_authority=getattr(request.app.state, "central_model_admin_authorizer", None))
    except PersonaKeyError as exc:
        return _error(exc.code, exc.status)
    except Exception as exc:
        log_swallowed_failure(log, event="persona_key_routes", stage="admin_persona_keys_issue", exc=exc)
        return _error("persona_key_unavailable", 503)
    confirmation = None
    # #9475 후속: 구글 정준 행의 이메일은 이미 구글 로그인에서 서버가 확인했다.
    # 확정 계약은 비밀번호 자격 시대를 묶으므로 이 한 경우에서만 요구하지 않고,
    # 이메일 가입(비밀번호) 행과 공용 로그인 행은 지금처럼 확인을 요구한다.
    if not await store.is_canonical_google_account(row["account_id"]):
        try:
            confirmation = await confirm_persona_key_email(request.app.state, row["account_id"])
        except PersonaEmailConfirmationError:
            try:
                await store.revoke(row["id"])  # fail closed: no key without the auth decision
            except Exception as exc:
                log_swallowed_failure(
                    log, event="persona_key_routes", stage="key_revoke_rollback", exc=exc)
                return _error("persona_key_rollback_failed", 503)
            return _error("persona_email_confirmation_failed", 503)
    return _json({"ok": True, "key": key, "persona_key": row,
                  "email_confirmation_updated": confirmation["updated"] if confirmation else None})


async def admin_persona_keys_list(request):
    denied = await _central_admin(request)
    if denied is not None:
        return denied
    store = _store(request)
    if store is None:
        return _error("persona_key_unavailable", 503)
    try:
        rows = await store.list_all()
    except Exception as exc:
        log_swallowed_failure(
            log, event="persona_key_routes", stage="key_list", exc=exc)
        return _error("persona_key_unavailable", 503)
    return _json({"ok": True, "persona_keys": [public_row(r) for r in rows]})


async def admin_persona_keys_revoke(request):
    denied = await _central_admin(request)
    if denied is not None:
        return denied
    store = _store(request)
    if store is None:
        return _error("persona_key_unavailable", 503)
    key_id = request.path_params.get("key_id", "")
    if KEY_ID_RE.fullmatch(key_id) is None:
        return _error("persona_key_not_found", 404)
    try:
        row = await store.revoke(key_id)
    except Exception as exc:
        log_swallowed_failure(
            log, event="persona_key_routes", stage="key_revoke", exc=exc)
        return _error("persona_key_unavailable", 503)
    if row is None:
        return _error("persona_key_not_found", 404)
    # #9565 2단계: 키 폐기는 등급 캐시도 같은 자리에서 버리고 세대 번호로 다른 워커에 알린다.
    # 세션 자체의 거부는 가드가 요청마다 폐기 상태를 다시 읽어 판정한다.
    from .session_identity_cache import invalidate_session_identity
    await invalidate_session_identity(
        request, user_id=row.get("user_id") or row.get("account_id"), share=True,
        confirm_generation=True)
    audit = _audit(request)
    if audit is not None:
        await audit.append(actor_user_id=current_user_id(request), action="persona_key_revoke",
                           target_type="persona_key", target_id=key_id)
    return _json({"ok": True, "persona_key": public_row(row)})


def register_persona_key_routes(routes: list) -> None:
    routes.extend([
        Route("/api/auth/persona-key", persona_key_login, methods=["POST"]),
        Route("/api/admin/persona-keys", admin_persona_keys_issue, methods=["POST"]),
        Route("/api/admin/persona-keys", admin_persona_keys_list, methods=["GET"]),
        Route("/api/admin/persona-keys/{key_id}/revoke", admin_persona_keys_revoke, methods=["POST"]),
    ])
