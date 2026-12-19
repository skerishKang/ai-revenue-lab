"""#9555 0단계: 보기 전용 관리자 세션의 읽기 응답에서 개인 식별 값을 가린다.

보기 전용(VIEW_ONLY) 계정은 관리자 화면을 "보기만" 한다. 화면 디자인에 필요한
값은 그대로 두되, 회원의 이메일과 이름이 응답에 실려 나가지 않게 서버에서
가린다. 이메일은 앞 두 글자 + ``***@도메인``(``ch***@padiem.net`` 모양), 이름은
첫 글자 + ``*``다. 의견 본문·화면 첨부·보낸 사람 소개는 디자인에 필요하므로
그대로 둔다. 총관리자(ADMIN·SUPER_ADMIN) 응답은 원본 그대로다.

가림은 값 자체를 바꾸는 것이지 필드를 지우는 것이 아니다: 화면이 같은 모양으로
읽히게 하기 위해 키는 유지하고 값만 바꾼다. 사용자 식별자(``usr_…``)는
가짜 값이 아니어서 화면 연결에 쓰이므로 가리지 않는다.
"""
from __future__ import annotations

from typing import Any

_EMAIL_KEYS = frozenset({"email", "sender_email"})
_NAME_KEYS = frozenset(
    {"display_name", "sender_display", "external_account_name", "actor_label"}
)
MASK_VISIBLE_EMAIL_CHARS = 2  # tier-limit-keep: 1 보안 — 화면 가림 글자 수, 사용량 한도 아님
MASK_VISIBLE_NAME_CHARS = 1  # tier-limit-keep: 1 보안 — 화면 가림 글자 수, 사용량 한도 아님
_SENDER_LABEL_KEY = "sender_label"
_KEEP_LABELS = frozenset({"익명", "AI 고객", "사람 고객"})
_LABEL_SEPARATOR = " · "


def mask_email(value: str) -> str:
    """이메일은 앞 두 글자 + *** + 도메인으로 가린다(ch***@padiem.net 모양)."""
    local, separator, domain = value.partition("@")
    if not separator:
        return value[:MASK_VISIBLE_NAME_CHARS] + "*" if value else value
    head = (
        local[:MASK_VISIBLE_EMAIL_CHARS] + "***"
        if len(local) > MASK_VISIBLE_EMAIL_CHARS
        else local[:MASK_VISIBLE_NAME_CHARS] + "*"
    )
    return head + separator + domain


def mask_name(value: str) -> str:
    """이름은 첫 글자 + *로 가린다."""
    return value[:MASK_VISIBLE_NAME_CHARS] + "*" if value else value


def _mask_sender_label(value: str) -> str:
    """운영센터 보낸 사람 표시에서 이름 부분만 가린다.

    '별명 · AI 고객' 모양은 별명만 가리고 고객 구분은 남긴다. '익명'과 고객
    구분만 있는 표시는 이름이 없으므로 그대로 둔다. 구분 없는 값은 이름으로
    보고 가린다.
    """
    head, separator, tail = value.partition(_LABEL_SEPARATOR)
    if separator and tail in _KEEP_LABELS:
        return mask_name(head) + separator + tail
    if value in _KEEP_LABELS:
        return value
    return mask_name(value)


def mask_payload(value: Any) -> Any:
    """응답 값을 깊이 돌며 개인 식별 키의 문자열 값만 가린다."""
    if isinstance(value, dict):
        masked: dict[str, Any] = {}
        for key, item in value.items():
            if isinstance(item, str):
                if key in _EMAIL_KEYS:
                    masked[key] = mask_email(item)
                    continue
                if key in _NAME_KEYS:
                    masked[key] = mask_name(item)
                    continue
                if key == _SENDER_LABEL_KEY:
                    masked[key] = _mask_sender_label(item)
                    continue
            masked[key] = mask_payload(item)
        return masked
    if isinstance(value, list):
        return [mask_payload(item) for item in value]
    return value


def view_only_masked(request: Any, payload: Any) -> Any:
    """보기 전용 세션이면 가린 값을, 다른 역할이면 원본을 돌려준다.

    문(``_central_admin``)이 요청에 세운 표식만 본다. 표식이 없으면(다른
    가드를 통과한 경로) 원본을 돌려 가림이 조용히 빠지지 않게 한다.
    """
    # The guard marks the per-request scope; the state attribute is only a
    # fallback for direct unit stubs. Scope is request-private by
    # construction, so a view-only read can never mask a later
    # SUPER_ADMIN/ADMIN response through a shared state dict.
    scope = getattr(request, "scope", None) or {}
    if scope.get("admin_view_only") or getattr(request.state, "admin_view_only", False):
        return mask_payload(payload)
    return payload
