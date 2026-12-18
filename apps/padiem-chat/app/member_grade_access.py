from __future__ import annotations

import logging
import time

from starlette.responses import JSONResponse

from . import worker_cache_generation as _generation
from .model_policy import ClawExecutionGrade
from .model_policy import bind_verified_member_grade
from .platform_model_authority import is_model_admin
from .session_identity_cache import cache_for_request as _identity_cache_for_request
from .session_identity_cache import session_material_for
from .session_identity_cache import ttl_seconds as _identity_cache_ttl_seconds
from .swallowed_failure_log import log_swallowed_failure

_log = logging.getLogger(__name__)

GRADES = ("free", "plus", "pro", "max")


class MemberGradeUnavailable(RuntimeError):
    """The stored membership record could not be read; no tier is guessed."""


def member_grade_unavailable_response() -> JSONResponse:
    return JSONResponse(
        {"error": {"code": "member_grade_unavailable",
                   "message": "잠시 후 다시 시도해 주세요"}},
        status_code=503,
    )


def _isolated_mock_runtime(settings) -> bool:
    """True only for a bare mock fixture carrying no deployment identity.

    A production Worker can run with runtime_mode="mock" when live execution is
    not armed (worker_config.apply_live_deadman_switch) or a binding is missing.
    Such a deployment still carries auth, public origin, session or B14
    configuration; only an isolated fixture has none of them, so only that
    fixture keeps the mock max grade.
    """
    if getattr(settings, "runtime_mode", None) != "mock":
        return False
    if getattr(settings, "local_dev", False):
        return False
    if getattr(settings, "live_enabled", False):
        return False
    auth_mode = getattr(settings, "auth_mode", None)
    if auth_mode not in (None, "", "off"):
        return False
    if getattr(settings, "public_base_url", None):
        return False
    if getattr(settings, "public_base_urls", None):
        return False
    if getattr(settings, "b14_base_url", None):
        return False
    if getattr(settings, "b66_quote_base_url", None):
        return False
    if getattr(settings, "file_lane_origin", None):
        return False
    if getattr(settings, "session_secret", None):
        return False
    if getattr(settings, "custom_key_secret", None):
        return False
    if getattr(settings, "quota_salt", None):
        return False
    return True

#: How long one account's connector-grade determination is reused, in this
#: process only. The engine-pc-files route runs on the same database as Chat
#: (#21), so its per-request admin lookup must not repeat for every poll or
#: result call. A failed or unknown determination is never stored, so the next
#: request asks again; a real answer (admin or member) is reused for the TTL.
#: #9565 검토: entries also carry the shared generation stamp and are dropped
#: by invalidate_pc_tool_limits on logout, role/grade changes and account
#: deactivation, so a demotion does not keep admin limits for the TTL.
PC_TOOL_LIMITS_CACHE_SECONDS = 60.0
_PC_TOOL_LIMITS_CACHE: dict[str, tuple[float, object, int | None]] = {}
_PC_TOOL_LIMITS_CACHE_MAX = 1024


def _cached_pc_tool_limits(user_id: str, now: float, generation_stamp, generation_ok: bool):
    entry = _PC_TOOL_LIMITS_CACHE.get(user_id)
    if entry is None:
        return None
    if not generation_ok:
        return None
    if 0.0 <= now - entry[0] < PC_TOOL_LIMITS_CACHE_SECONDS:
        if _generation.is_stale(entry[2], generation_stamp) or (
                entry[2] is None and isinstance(generation_stamp, int)):
            _PC_TOOL_LIMITS_CACHE.pop(user_id, None)
            return None
        return entry[1]
    _PC_TOOL_LIMITS_CACHE.pop(user_id, None)
    return None


def _remember_pc_tool_limits(user_id: str, limits, now: float, generation_stamp=None) -> None:
    if len(_PC_TOOL_LIMITS_CACHE) >= _PC_TOOL_LIMITS_CACHE_MAX:
        for key, (stamp, _limits, _gen) in list(_PC_TOOL_LIMITS_CACHE.items()):
            if not 0.0 <= now - stamp < PC_TOOL_LIMITS_CACHE_SECONDS:
                _PC_TOOL_LIMITS_CACHE.pop(key, None)
    _PC_TOOL_LIMITS_CACHE[user_id] = (now, limits, generation_stamp)


def invalidate_pc_tool_limits(user_id: str | None = None) -> None:
    """관리자 제한 캐시를 즉시 비운다. 사용자 미지정 시 전부 비운다."""

    if user_id is None:
        _PC_TOOL_LIMITS_CACHE.clear()
        return
    _PC_TOOL_LIMITS_CACHE.pop(user_id, None)


async def _pc_generation(request):
    """(정상 여부, 지금 세대). 조회 실패면 정상이 아니라고 답해 캐시를 쓰지 않는다."""

    store = _generation.store_for_request(request)
    if store is None:
        return True, None
    try:
        return True, await _generation.read_current_strict(
            store, _generation.IDENTITY_AUTH_SESSION)
    except Exception:  # noqa: BLE001 - 세대 조회 실패 시 닫힌 쪽으로 간다
        _log.warning("pc tool limits generation read failed; resolving fresh",
                     exc_info=True)
        return False, None


def _known_grade(access):
    if isinstance(access, dict) and access.get("status") == "approved":
        tier = access.get("tier")
        if isinstance(tier, str) and tier.lower() in GRADES:
            return tier.lower()
    return None


async def verified_pc_tool_limits(request, user_id):
    """The one connector-grade decision: proven admin, else the member row.

    An unreadable or unknown authority is never the admin row (owner decision
    2026-11-29). The read/image bounds themselves live in one table.

    The answer is reused per account for :data:`PC_TOOL_LIMITS_CACHE_SECONDS`
    in this process only, because this decision runs on the connector request
    path that shares Chat's database (#21). A failed or unknown lookup is not
    stored: the caller gets the member row and the next request asks again.
    """
    from padiem_ai_core.pc_tool_limits import limits_for_admin

    key = user_id if isinstance(user_id, str) and user_id else None
    now = time.monotonic()
    generation_ok, generation_stamp = (True, None)
    if key is not None:
        generation_ok, generation_stamp = await _pc_generation(request)
        cached = _cached_pc_tool_limits(key, now, generation_stamp, generation_ok)
        if cached is not None:
            return cached
    try:
        admin = await is_model_admin(request, key) if key is not None else None
    except Exception:
        admin = None
    if admin is None:
        # Unknown principal or unreadable authority: never the admin row and
        # never remembered, so the next request re-checks.
        return limits_for_admin(False)
    limits = limits_for_admin(admin is True)
    if key is not None and generation_ok:
        _remember_pc_tool_limits(key, limits, now, generation_stamp)
    return limits


async def _grade_fingerprint(request, user_id):
    """판정 입력 중 로컬에서 싸게 다시 읽는 부분의 지문(등급 기록·역할·구글 관리자).

    원격 권위(중앙 관리자 확인)는 읽지 않는다. 그쪽 변경은 무효화 통로와 저장소
    변경 자리가 세대 번호로 알리고, 이 지문은 같은 DB를 직접 바꾸는 변경까지
    다음 조회에서 보이게 한다. 읽기에 실패하면 매번 다른 표식을 돌려줘
    캐시가 서지 않게 한다.
    """

    unreadable = object()
    store = getattr(request.app.state, "b66_member_admin_store", None)
    tier_part = None
    read = getattr(store, "runtime_access", None) if store is not None else None
    if callable(read):
        try:
            access = await read(user_id)
            tier_part = (str(access.get("status")), str(access.get("tier"))) \
                if isinstance(access, dict) else None
        except Exception:  # noqa: BLE001
            tier_part = unreadable
    try:
        from .platform_admin_authority import platform_authority_for

        role_part = await platform_authority_for(request).stored_role_for(user_id)
    except Exception:  # noqa: BLE001
        role_part = unreadable
    google_part = None
    verify = getattr(store, "is_google_admin", None) if store is not None else None
    if callable(verify):
        try:
            google_part = await verify(user_id) is True
        except Exception:  # noqa: BLE001
            google_part = unreadable
    return (tier_part, role_part, google_part)


async def verified_member_grade(request, user_id, access=None):
    """등급 판정. 같은 세션의 짧은 캐시가 있으면 재사용하고 없으면 새로 해석한다.

    호출자가 이미 증명한 ``access``를 넘긴 경로나 세션 재료가 없는 호출은
    캐시를 쓰지 않고 그대로 해석한다(#9565 2단계). 캐시 적중이어도 판정 입력의
    지문이 바뀌었으면 다시 해석한다. 저장소 읽기 실패는 503 응답으로 답하고
    기본 등급으로 내려가지 않는다.
    """

    try:
        if access is None and _identity_cache_ttl_seconds() > 0:
            material = session_material_for(request)
            if material and isinstance(user_id, str) and user_id:
                cache = _identity_cache_for_request(request)
                fingerprint = await _grade_fingerprint(request, user_id)

                async def loader():
                    grade = await _resolve_member_grade_uncached(request, user_id, None)
                    return (grade, fingerprint)

                grade, cached_fingerprint = await cache.get_or_load(
                    request=request,
                    session_material=material,
                    user_id=user_id,
                    loader=loader,
                )
                if cached_fingerprint != fingerprint:
                    cache.pop(material)
                    grade, _ = await cache.get_or_load(
                        request=request,
                        session_material=material,
                        user_id=user_id,
                        loader=loader,
                    )
                bind_verified_member_grade(grade)
                return grade
        return await _resolve_member_grade_uncached(request, user_id, access)
    except MemberGradeUnavailable:
        return member_grade_unavailable_response()


async def _resolve_member_grade_uncached(request, user_id, access=None):
    # Reuse the authenticated account's existing server-side member record.
    # Missing/unreadable membership evidence never grants a paid tier.
    # The Google-verified owner has the maximum model grade independently
    # of customer membership. Never trust a client-supplied admin flag.
    #
    # #5483: the administrator model ceiling is judged by the same server
    # authority that already reveals the administrator hub, so an account the
    # server proves to be an administrator is never locked to the ordinary
    # member grade. The member record below stays the only source of a paid
    # grade for everybody else.
    if await is_model_admin(request, user_id):
        bind_verified_member_grade("max")
        return "max"
    known = _known_grade(access)
    if known is not None:
        bind_verified_member_grade(known)
        return known
    store = getattr(request.app.state, "b66_member_admin_store", None)
    read = getattr(store, "runtime_access", None) if store is not None else None
    if callable(read) and isinstance(user_id, str) and user_id:
        try:
            candidate = await read(user_id)
            known = _known_grade(candidate)
            if known is not None:
                bind_verified_member_grade(known)
                return known
        except Exception as exc:
            log_swallowed_failure(
                _log, event="member_grade_access",
                stage="resolve_member_grade_runtime_access", exc=exc)
            raise MemberGradeUnavailable() from exc
    # No live member grade is configured in an isolated mock app. Only bare
    # test fixtures may exercise paid grades without real credentials; a
    # deployment running in mock mode (deadman switch or missing bindings)
    # never receives max.
    settings = getattr(request.app.state, "settings", None)
    if _isolated_mock_runtime(settings) or (store is not None and not callable(read)):
        bind_verified_member_grade("max")
        return "max"
    bind_verified_member_grade("free")
    return "free"


async def selected_admin_denial(request, user_id):
    """Gate the administrator-only Chat model through the verified operator admin.

    Authority is the product's own B66 member-admin store, which matches the
    D1-verified Google subject against the trusted owner email — the same
    server-side identity that already gates B66 admin APIs. Never infer this
    role from a username, email, member grade, browser flag or tier. Forged or
    ordinary sessions are rejected here, before model policy. The CENTRAL
    cross-product model APIs keep their separate central authorizer untouched.
    """
    settings = getattr(request.app.state, "settings", None)
    if not user_id and getattr(settings, "runtime_mode", None) != "mock":
        return JSONResponse({"error": {"code": "unauthorized", "message": "로그인이 필요합니다."}}, status_code=401)
    store = getattr(request.app.state, "b66_member_admin_store", None)
    verify = getattr(store, "is_google_admin", None)
    if not callable(verify):
        return JSONResponse({"error": {"code": "admin_unavailable", "message": "관리자 확인 기능을 사용할 수 없습니다."}}, status_code=503)
    try:
        is_admin = await verify(user_id)
    except Exception as exc:
        log_swallowed_failure(
            _log, event="member_grade_access",
            stage="selected_admin_denial", exc=exc)
        return JSONResponse({"error": {"code": "admin_unavailable", "message": "관리자 확인에 실패했습니다. 잠시 후 다시 시도해 주세요."}}, status_code=503)
    if is_admin is not True:
        return JSONResponse({"error": {"code": "admin_forbidden", "message": "관리자 전용 기능입니다."}}, status_code=403)
    return None


async def selected_grade_denial(request, user_id, selected_grade):
    if not isinstance(selected_grade, str) or selected_grade.lower() not in GRADES:
        return JSONResponse({"error": {"code": "invalid_tier", "message": "지원하지 않는 AI 등급입니다."}}, status_code=422)
    settings = getattr(request.app.state, "settings", None)
    if not user_id and getattr(settings, "runtime_mode", None) != "mock":
        return JSONResponse({"error": {"code": "unauthorized", "message": "로그인이 필요합니다."}}, status_code=401)
    allowed = await verified_member_grade(request, user_id)
    if isinstance(allowed, JSONResponse):
        return allowed
    if GRADES.index(selected_grade.lower()) > GRADES.index(allowed):
        return JSONResponse({"error": {"code": "tier_not_available", "message": "회원 등급 이하의 AI 등급을 선택해 주세요."}}, status_code=403)
    return None


async def claw_execution_tier_denial(request, user_id, grade: ClawExecutionGrade):
    """Refuse a Claw execution whose grade the server cannot grant.

    #5223: the administrator lane is judged by the operator admin authority
    (``selected_admin_denial``) and the member grades by the verified
    membership (``selected_grade_denial``). A browser-supplied grade is never
    an authority by itself, and both Claw lanes go through this one
    dispatcher, so a lane cannot refuse a valid administrator or accept a
    forged one.
    """

    if grade.admin_lane:
        return await selected_admin_denial(request, user_id)
    return await selected_grade_denial(request, user_id, grade.tier_id)
