"""#2592: 다른 PADIEM 서비스의 등급 읽기 — Chat 회원 기록이 원본이다.

서버 간 읽기 전용 경로다. 인증은 러브트리 운영 알림(#8130,
``POST /api/ops/notify-event``)과 같은 사이트별 서비스 키 방식이지만,
키는 등급 읽기 전용으로, 서비스마다 하나씩 따로 둔다. 브라우저 자격증명으로는 읽지 않고,
응답에는 등급과 이유 코드만 싣는다(이메일·이름·다른 개인정보 없음).

계정 id는 주소가 아니라 본문 JSON으로만 받는다. 주소로 받으면 서버
접근 로그에 계정 id 원문이 남는다.
"""
from __future__ import annotations

import hashlib
import hmac
import inspect
import json
import logging
import os
import re

from starlette.responses import JSONResponse

from .bounded_request_body import read_bounded_request_body
from .swallowed_failure_log import log_swallowed_failure

_log = logging.getLogger(__name__)
_log.setLevel(logging.INFO)

#: 등급 읽기 전용 서비스 키 헤더. 운영 알림 키(``X-Padiem-Ops-Notify-Key``)와
#: 일부러 다른 헤더·다른 환경 변수로 둬서, 알림 키로는 등급을 읽지 못한다.
KEY_HEADER = "X-Padiem-Tier-Read-Key"
#: 서버 환경 변수 이름. 실제 값은 배포 때 CTO·대표가 넣는다(코드에 값 없음).
#: 쓸 수 있는 값이 하나도 없으면 API는 꺼진 상태(503)로 둔다.
KEY_ENV = "PADIEM_TIER_READ_KEY_LOVETREE"
#: 기록에 남길 서비스 이름 → 그 서비스의 키 이름.
SITE_KEY_ENVS = {
    "lovetree": KEY_ENV,
    "global-classroom": "PADIEM_TIER_READ_KEY_GLOBAL_CLASSROOM",
}
#: 이보다 짧은 키는 없는 것으로 본다. 설정 검사(check_config.py)와 같은 값이다.
MIN_KEY_CHARS = 16
#: 부르는 서비스가 짧게 캐시해도 되는 시간(초). 회원 한도가 아니라 응답 캐시 힌트다.
CACHE_SECONDS = 60  # tier-limit-keep: 2 등급 읽기 응답의 짧은 캐시 힌트 — 같은 계정의 반복 조회를 줄인다(회원 한도 아님)
#: PADIEM 공통 계정 id(canonical subject). 러브트리 검증과 같은 꼴이다.
ACCOUNT_ID = re.compile(r"^sub_[A-Za-z0-9_-]+$")
_GRADES = frozenset(("free", "plus", "pro", "max"))
#: Chat 제품 id. 정본 역방향 조회는 이 제품으로만 한다.
_CHAT_PRODUCT = "b62"

_NO_STORE = {
    'Cache-Control': 'private, no-store, max-age=0',
    'Pragma': 'no-cache',
    'X-Content-Type-Options': 'nosniff',
}


def _error(code, status):
    return JSONResponse(
        {'ok': False, 'error': {'code': code}},
        status_code=status, headers=dict(_NO_STORE),
    )


def _site_keys():
    """쓸 수 있는 키만 {서비스: 키}로 돌려준다.

    비었거나 짧은 키의 서비스는 빠진다. 두 서비스의 키가 같으면 누가 물었는지
    가릴 수 없으므로 아무 키도 쓰지 않는다.
    """
    keys = {}
    for site, name in SITE_KEY_ENVS.items():
        value = os.environ.get(name) or ""
        if len(value.strip()) >= MIN_KEY_CHARS:
            keys[site] = value
    if len({value.strip() for value in keys.values()}) != len(keys):
        return {}
    return keys


def _asking_site(keys, presented):
    """이 키를 낸 서비스 이름. 맞는 키가 없으면 None. 키 값은 기록·출력하지 않는다.

    고정 길이 다이제스트로 비교하고, 맞는 것을 찾아도 남은 키까지 모두 비교한다.
    """
    digest = hashlib.sha256(presented.encode("utf-8")).digest()
    found = None
    for site, expected in keys.items():
        if hmac.compare_digest(digest, hashlib.sha256(expected.encode("utf-8")).digest()):
            found = site
    return found


async def _maybe_await(value):
    return await value if inspect.isawaitable(value) else value


async def _resolve_chat_user_id(request, account_id):
    """공통 계정 id → Chat 회원 id. (회원 id 또는 None, 조회 경로가 붙어 있는지)

    정본(Control Plane) 역방향 조회가 먼저고, 붙어 있지 않거나 답하지
    못하면 로컬 검증 캐시의 역방향 조회를 보조로 쓴다. 둘 다 없으면
    "붙어 있지 않음"으로 돌려 호출 쪽이 꺼진 상태로 답하게 한다.
    """
    state = request.app.state
    authority = getattr(state, "control_plane_identity_authority", None)
    resolve = getattr(authority, "resolve_product_user_for_subject", None)
    if callable(resolve):
        try:
            user_id = await _maybe_await(
                resolve(product_id=_CHAT_PRODUCT, canonical_subject_id=account_id)
            )
        except Exception:  # noqa: BLE001 - 연결 없음은 오류가 아니라 free로 닫는다
            user_id = None
        if isinstance(user_id, str) and user_id:
            return user_id, True
    # 정본이 붙어 있지 않거나 연결을 답하지 못하면 로컬 보조를 본다.
    cache = getattr(state, "auth_validation_cache", None)
    local_resolve = getattr(cache, "resolve_local_product_user", None)
    if callable(local_resolve):
        try:
            local_user = await _maybe_await(local_resolve(account_id))
        except Exception:  # noqa: BLE001
            local_user = None
        if isinstance(local_user, str) and local_user:
            return local_user, True
        return None, True
    return None, callable(resolve)


async def _read_member_record(request, user_id):
    """Chat 회원 기록(status·tier)만 읽는다. 표시는 호출 쪽이 503으로 닫는다."""
    store = getattr(request.app.state, "b66_member_admin_store", None)
    read = getattr(store, "access_for_user", None)
    if not callable(read):
        read = getattr(store, "runtime_access", None)
    if not callable(read):
        return None, False
    try:
        return await _maybe_await(read(user_id)), True
    except Exception as exc:  # noqa: BLE001 - 읽지 못한 기록으로 등급을 지어내지 않는다
        log_swallowed_failure(
            _log, event="member_tier_read_routes", stage="read_member_record", exc=exc)
        return None, False


def _tier_from_record(record):
    if record is None:
        return "free", "no_member_record"
    if not isinstance(record, dict):
        return "free", "invalid_member_record"
    # 승인된 회원 기록만 등급을 준다. 보류·정지 등급은 free로 닫는다
    # (member_grade_access._known_grade와 같은 규칙).
    if record.get("status") != "approved":
        return "free", "not_approved"
    tier = record.get("tier")
    if isinstance(tier, str) and tier.lower() in _GRADES:
        return tier.lower(), "approved"
    return "free", "invalid_member_record"


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


async def _read_account_id(request):
    """본문 JSON에서 계정 id 하나만 읽는다. 중복 키·다른 키는 거절한다."""
    raw = await read_bounded_request_body(request, max_bytes=4096)  # tier-limit-keep: 3 받는 쪽 한계 — 계정 id 본문만 받는 요청의 크기 상한(회원 등급 한도 아님)
    data = json.loads(raw, object_pairs_hook=_unique_object)
    if not isinstance(data, dict) or set(data) != {"account_id"}:
        raise ValueError("invalid tier read request")
    account_id = data["account_id"]
    if type(account_id) is not str or ACCOUNT_ID.fullmatch(account_id) is None:
        raise ValueError("invalid tier read request")
    return account_id


async def member_tier_read(request):
    """POST /api/ops/member-tier — 본문의 계정 id로 등급만 돌려준다."""
    site_keys = _site_keys()
    if not site_keys:
        return _error("tier_read_not_configured", 503)
    keys = request.headers.getlist(KEY_HEADER)
    if (len(keys) != 1 or not keys[0] or request.headers.get("cookie")
            or request.headers.get("authorization") or request.headers.get("origin")):
        return _error("tier_read_unauthorized", 401)
    site = _asking_site(site_keys, keys[0])
    if site is None:
        return _error("tier_read_unauthorized", 401)
    if request.query_params:
        return _error("tier_read_invalid_request", 400)
    try:
        if (request.headers.get("content-type", "").split(";")[0].strip().lower()
                != "application/json"):
            raise ValueError("invalid tier read request")
        account_id = await _read_account_id(request)
    except (ValueError, UnicodeError, RecursionError):
        return _error("tier_read_invalid_request", 400)

    user_id, wired = await _resolve_chat_user_id(request, account_id)
    if not wired:
        return _error("tier_read_unavailable", 503)
    if user_id is None:
        tier, reason = "free", "no_chat_link"
    else:
        record, readable = await _read_member_record(request, user_id)
        if not readable:
            return _error("tier_read_unavailable", 503)
        tier, reason = _tier_from_record(record)

    # 호출 기록 한 줄: 서비스·시각(로그)·해시만 남긴다. 계정 id 원문과
    # 키 값은 절대 남기지 않는다.
    account_hash = hashlib.sha256(account_id.encode("utf-8")).hexdigest()
    _log.info("tier_read site=%s account_hash=%s tier=%s reason=%s",
              site, account_hash, tier, reason)
    headers = {
        'Cache-Control': f'private, max-age={CACHE_SECONDS}',
        'X-Content-Type-Options': 'nosniff',
    }
    return JSONResponse(
        {"ok": True, "tier": tier, "reason": reason, "cache_seconds": CACHE_SECONDS},
        status_code=200, headers=headers,
    )


def register_member_tier_read_routes(routes: list) -> None:
    from starlette.routing import Route
    routes.append(
        Route('/api/ops/member-tier', member_tier_read, methods=['POST']),
    )
