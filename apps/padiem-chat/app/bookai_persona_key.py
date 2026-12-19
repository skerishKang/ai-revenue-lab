"""#9374: AI 고객 키로 북AI 에 들어가기 — 컴2 쪽 확인 통로.

키 저장소는 Chat 의 것(persona_keys, users.ai_tester)을 그대로 쓴다. 새 표도, 새 비밀도 없다.
북AI Pages Worker 가 기록 서명과 같은 비밀(BOOKAI_COM2_SYNC_SECRET)로 서명해 부른다.
서명 글자에 경로가 들어가므로 기록 요청의 서명을 이 통로에 돌려 쓸 수 없고, 그 반대도 같다.

  POST /api/bookai/persona-key/login  {"key","ip"}  → 키가 살아 있으면 그 계정의 북AI 계정 번호(sub_)
  POST /api/bookai/persona-key/check  {"key_id"}    → 그 키가 지금도 살아 있는지

계정 번호는 계정 탈퇴가 북AI 기록을 지울 때 쓰는 기존 연결 조회(account_deletion.resolve_bookai_user)로
얻는다. 그래서 키 세션의 기록은 일반 로그인과 같은 계정에 붙고, 탈퇴하면 같이 지워진다.
실패 응답은 Chat 의 키 로그인과 같다: 모두 401 persona_key_invalid, 같은 곳의 반복 실패는 429.
키 원본은 요청 본문에만 있고 응답·기록·로그 어디에도 남기지 않는다.
"""
from __future__ import annotations

import json
import logging
import time

from starlette.responses import JSONResponse
from starlette.routing import Route

from .auth_abuse import IDENTIFIER_DAILY_FAILURE_LIMIT
from .bounded_request_body import RequestBodyTooLarge, read_bounded_request_body
from .com2_hmac import signature_matches, signature_time_error
from .persona_key_store import KEY_ID_RE, KEY_RE, account_is_admin
from .swallowed_failure_log import log_swallowed_failure

log = logging.getLogger(__name__)

LOGIN_PATH = "/api/bookai/persona-key/login"
CHECK_PATH = "/api/bookai/persona-key/check"
# 사용자 계정이 아니라 이 통로를 부르는 북AI Worker 하나만 쓰는 고정 서명 주체.
GATE_SUBJECT = "sub_bookai_persona_key_gate"
MAX_BODY_BYTES = 1024  # tier-limit-keep: 3 key 한 개와 주소 한 줄이면 충분한 받는 쪽 한계
MAX_IP_CHARS = 64  # tier-limit-keep: 3 IPv6 텍스트가 들어가는 한계
_NO_STORE = {"cache-control": "private, no-store, max-age=0", "pragma": "no-cache",
             "x-content-type-options": "nosniff"}


def _reply(payload, status=200):
    return JSONResponse(payload, status_code=status, headers=dict(_NO_STORE))


def _error(code, status):
    return _reply({"error": {"code": code}}, status)


async def resolve_persona_subject(request, user_id):
    """이 Chat 계정의 북AI 계정 번호(sub_). 한 개로 확정되지 않으면 None.

    계정 탈퇴가 북AI 기록을 찾는 길(provider_subject 표시·신원 그림자·연결 캐시)과 그 권한 확인을
    그대로 쓴다. 번호를 이메일 같은 값으로 짐작하지 않는다.
    """
    from .account_deletion import (_account_link_subjects, _shadow_canonical_subject,
                                   bookai_subjects)
    from .bookai_account_deletion import resolve_bookai_user
    from .history import _row_to_dict

    db = request.app.state.account_data_db
    row = _row_to_dict(await db.prepare(
        "SELECT provider_subject FROM users WHERE id = ?").bind(user_id).first())
    shadow = await _shadow_canonical_subject(db, user_id)
    subjects = bookai_subjects(
        (row or {}).get("provider_subject"),
        [*((shadow,) if shadow else ()), *await _account_link_subjects(db, user_id)])
    if len(subjects) != 1:
        return None
    try:
        owner_id, _row = await resolve_bookai_user(request, subjects[0])
    except ValueError:
        return None
    return subjects[0] if owner_id == user_id else None


class BookAIPersonaKeyService:
    def __init__(self, *, env, clock=time.time):
        self._secret = env.get("BOOKAI_COM2_SYNC_SECRET", "")
        self._clock = clock

    async def _signed_body(self, request, path):
        """서명·시각·본문 크기를 확인한 본문. 실패하면 (None, 응답)."""
        if not isinstance(self._secret, str) or not self._secret:
            return None, _error("sync_unavailable", 503)
        if request.url.path != path or request.scope.get("query_string"):
            return None, _error("invalid_request", 400)
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            return None, _error("invalid_request", 415)
        subject = request.headers.get("x-bookai-subject", "")
        timestamp = request.headers.get("x-bookai-timestamp", "")
        signature = request.headers.get("x-bookai-signature", "")
        if subject != GATE_SUBJECT or signature_time_error(timestamp, signature, now=self._clock()):
            return None, _error("authentication_required", 401)
        try:
            body = await read_bounded_request_body(request, max_bytes=MAX_BODY_BYTES)
        except RequestBodyTooLarge:
            return None, _error("invalid_request", 413)
        if (signature_time_error(timestamp, signature, now=self._clock())
                or not signature_matches(secret=self._secret, method="POST", path=path,
                                         timestamp=timestamp, subject=subject, body=body,
                                         signature=signature)):
            return None, _error("authentication_required", 401)
        return body, None

    @staticmethod
    def _json(body, fields):
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeError, ValueError, RecursionError):
            return None
        return data if isinstance(data, dict) and set(data) == fields else None

    async def _failure(self, request, ip):
        """모든 실패는 같은 401. 같은 곳의 반복 실패는 429 (Chat 키 로그인과 같은 계량기·한도)."""
        gate = getattr(request.app.state, "auth_abuse_gate", None)
        if gate is not None:
            try:
                window = await gate.record_failure_window(
                    identifier="bookai-persona-key:" + ip, raw_ip=ip)
            except Exception as exc:
                log_swallowed_failure(
                    log, event="bookai_persona_key",
                    stage="failure_rate_limit", exc=exc)
                return _error("auth_storage_error", 503)
            if getattr(window, "reason", None) == "authority_unavailable":
                return _error("auth_storage_error", 503)
            if window.identifier_failures > IDENTIFIER_DAILY_FAILURE_LIMIT:
                return _error("persona_key_rate_limited", 429)
        return _error("persona_key_invalid", 401)

    async def _live_key_row(self, request, key):
        store = request.app.state.persona_key_store
        row = await store.find_live_by_key(key)
        if row is not None and await account_is_admin(
                getattr(request.app.state, "central_model_admin_authorizer", None), row["user_id"]):
            return None
        return row

    async def login(self, request):
        body, refused = await self._signed_body(request, LOGIN_PATH)
        if refused is not None:
            return refused
        data = self._json(body, {"key", "ip"})
        if data is None:
            return _error("invalid_request", 400)
        ip = data["ip"] if (isinstance(data["ip"], str) and 0 < len(data["ip"]) <= MAX_IP_CHARS  # tier-limit-keep: 3 받는 쪽 한계
            and data["ip"].isprintable()) else "unavailable"
        key = data["key"]
        if getattr(request.app.state, "persona_key_store", None) is None:
            return _error("auth_unavailable", 503)
        if not isinstance(key, str) or KEY_RE.fullmatch(key) is None:
            return await self._failure(request, ip)
        try:
            row = await self._live_key_row(request, key)
        except Exception as exc:
            log_swallowed_failure(
                log, event="bookai_persona_key", stage="persona_key_login", exc=exc)
            return _error("auth_storage_error", 503)
        if row is None:
            return await self._failure(request, ip)
        audit = getattr(request.app.state, "ops_audit_store", None)
        try:
            subject = await resolve_persona_subject(request, row["user_id"])
        except Exception as exc:
            log_swallowed_failure(
                log, event="bookai_persona_key",
                stage="persona_key_login_subject", exc=exc)
            return _error("auth_storage_error", 503)
        if subject is None:
            # 살아 있는 키인데 이 계정에 북AI 계정이 연결돼 있지 않다. 공격이 아니므로 반복 실패에
            # 세지 않고, 응답은 다른 실패와 같게 두며, 원인은 기록에만 남긴다.
            if audit is not None:
                await audit.append(actor_user_id=row["user_id"], action="persona_key_login_refused",
                                   target_type="persona_key", target_id=row["id"],
                                   detail={"product": "bookai", "reason": "no_bookai_account"})
            return _error("persona_key_invalid", 401)
        try:
            await request.app.state.persona_key_store.touch(row["id"])
        except Exception as exc:
            log_swallowed_failure(
                log, event="bookai_persona_key",
                stage="persona_key_login_touch", exc=exc)
        if audit is not None:
            await audit.append(actor_user_id=row["user_id"], action="persona_key_login",
                               target_type="persona_key", target_id=row["id"],
                               detail={"product": "bookai"})
        return _reply({"ok": True, "subject": subject, "key_id": row["id"],
                       "display_name": row.get("display_name") or ""})

    async def check(self, request):
        body, refused = await self._signed_body(request, CHECK_PATH)
        if refused is not None:
            return refused
        data = self._json(body, {"key_id"})
        key_id = data["key_id"] if data is not None else None
        if not isinstance(key_id, str) or KEY_ID_RE.fullmatch(key_id) is None:
            return _error("invalid_request", 400)
        store = getattr(request.app.state, "persona_key_store", None)
        if store is None:
            return _error("auth_unavailable", 503)
        try:
            row = await store.get(key_id)
            live = row is not None and not await store.is_revoked(key_id) and not await account_is_admin(
                getattr(request.app.state, "central_model_admin_authorizer", None), row["user_id"])
        except Exception as exc:
            log_swallowed_failure(
                log, event="bookai_persona_key", stage="persona_key_check", exc=exc)
            return _error("auth_storage_error", 503)
        return _reply({"live": bool(live)})


def install_bookai_persona_key_routes(app, *, env, clock=time.time):
    service = BookAIPersonaKeyService(env=env, clock=clock)
    app.state.bookai_persona_key_service = service
    app.router.routes.insert(0, Route(LOGIN_PATH, service.login, methods=["POST"]))
    app.router.routes.insert(0, Route(CHECK_PATH, service.check, methods=["POST"]))
    return service
