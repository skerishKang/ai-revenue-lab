"""#9377: 키 세션에서 막는 것은 셋뿐 — 비밀번호 바꾸기, 계정 탈퇴, 결제.

그 밖의 제한은 만들지 않는다. 막을 라우트는 맨 앞에서 `refuse_in_persona_key_session` 을 부른다.
"""
from __future__ import annotations

from starlette.responses import JSONResponse

from .auth import SESSION_COOKIE, decode_session_claims

PERSONA_KEY_BLOCKED_ACTIONS = ("password_change", "account_delete", "payment")
PERSONA_KEY_FORBIDDEN_CODE = "persona_key_session_forbidden"


def persona_key_id_of(request) -> str | None:
    """키 세션이면 그 키의 식별자(키 원본·해시가 아니다), 아니면 None."""
    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        return None
    claims = decode_session_claims(settings, request.cookies.get(SESSION_COOKIE))
    return None if claims is None else claims.persona_key_id


def refuse_in_persona_key_session(request) -> JSONResponse | None:
    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        return None
    claims = decode_session_claims(settings, request.cookies.get(SESSION_COOKIE))
    if claims is None or claims.persona_key_id is None:
        return None
    return JSONResponse(
        {"error": {"code": PERSONA_KEY_FORBIDDEN_CODE,
                   "message": "키로 연 세션에서는 이 기능을 쓸 수 없습니다."}},
        status_code=403)
