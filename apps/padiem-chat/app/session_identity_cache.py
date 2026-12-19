"""#9565 2단계: 세션별 짧은 신원 해석 캐시(등급 판정).

등급 판정(관리자 여부 + 멤버 등급)은 요청마다 같은 세션으로 반복 해석됐다.
권위 확인과 멤버 기록 읽기는 원격·저장소 왕복이라 부팅 요청마다 그 비용을 냈다.
이 캐시는 해석 결과를 세션 식별자의 해시 키로 기본 5초만 이 프로세스에 둔다
(``PADIEM_CHAT_IDENTITY_CACHE_SECONDS``, 0이면 끔, 최대 60초).

안전 규칙은 기존 캐시들과 같다.
* 키는 세션 식별자의 SHA-256 해시뿐이며 원문 토큰·세션 값은 저장하지 않는다.
* 항목은 저장할 때의 세대 번호(``worker_cache_generation``의 세션 범위)를 들고,
  조회 때 번호가 다르면 버리고 다시 해석한다. 그래서 다른 워커에서 무효화해도
  다음 조회에서 낡은 답이 서지 않는다. 표가 없으면(워커 1개) 번호 없이 동작하고,
  같은 프로세스의 무효화는 ``invalidate_auth_cache`` 경유 즉시 삭제로 닿는다.
* 무효화 전에 시작한 해석이 무효화 뒤에 캐시를 다시 채우지 못하게 세대(epoch)로 막는다.
* 해석이 실패로 새지 않는다: 로더가 예외를 올리면 그대로 전파되고 캐시에 남지 않는다.

이 캐시는 세션의 유효성 자체를 판단하지 않는다. 세션 거부·키 폐기 거부는
세션 가드가 요청마다 판정하며, 이 캐시는 그 뒤의 등급 해석만 짧게 재사용한다.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
import weakref
from typing import Any, Awaitable, Callable

from . import worker_cache_generation as generation
from .swallowed_failure_log import log_swallowed_failure

_log = logging.getLogger(__name__)

_ENV = "PADIEM_CHAT_IDENTITY_CACHE_SECONDS"
_DEFAULT_TTL_SECONDS = 5.0  # tier-limit-keep: 2 등급 해석 캐시 기본 보관 시간
_MAX_TTL_SECONDS = 60.0  # tier-limit-keep: 2 등급 해석 캐시 상한
_SCOPE = generation.IDENTITY_AUTH_SESSION


def ttl_seconds() -> float:
    """설정값(초). 잘못된 값은 기본 5초, 0은 캐시 끔, 상한은 60초."""

    raw = os.environ.get(_ENV, "").strip()
    try:
        value = float(raw) if raw else _DEFAULT_TTL_SECONDS
    except ValueError:
        return _DEFAULT_TTL_SECONDS
    if value < 0:
        return _DEFAULT_TTL_SECONDS
    return min(value, _MAX_TTL_SECONDS)


def _hash_key(material: str) -> str:
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def session_material_for(request: Any) -> str | None:
    """이 요청의 세션 식별 재료. 없으면(시험 대역 등) None — 캐시를 쓰지 않는다.

    가드가 이미 해석한 정규 세션 id를 우선하고, 없으면 세션 쿠키 값 자체를 재료로
    쓴다. 재료 원문은 꺼내 해시 키로만 쓰고 어디에도 저장하지 않는다.
    """

    try:
        from .auth import SESSION_COOKIE
        from .session_revocation_guard import session_verdict

        verdict = session_verdict(request)
        sid = getattr(verdict, "canonical_session_id", None)
        if isinstance(sid, str) and sid:
            return sid
        cookies = getattr(request, "cookies", None)
        token = cookies.get(SESSION_COOKIE) if hasattr(cookies, "get") else None
        if isinstance(token, str) and token:
            return token
    except Exception as exc:  # noqa: BLE001 - 재료가 없으면 캐시를 쓰지 않는 쪽이 안전하다
        log_swallowed_failure(
            _log, event="session_identity_cache", stage="session_material_for", exc=exc)
        return None
    return None


#: 이 프로세스에서 살아 있는 캐시 인스턴스들(앱 단위 + 공용).
_LIVE_CACHES: "weakref.WeakSet[SessionIdentityCache]" = weakref.WeakSet()


def invalidate_everywhere(*, user_id: str | None = None,
                          session_id: str | None = None) -> None:
    """이 프로세스의 모든 캐시 인스턴스에서 해당 항목을 버린다.

    저장소(역할·등급)를 직접 바꾸는 경로는 요청을 거치지 않으므로 앱 인스턴스를
    특정할 수 없다. 무효화 사건은 드물어 전 인스턴스를 비우는 편이 안전하다.
    """

    for cache in list(_LIVE_CACHES):
        cache.invalidate(user_id=user_id, session_id=session_id)


async def invalidate_for_target_change(db: Any, user_id: str) -> None:
    """저장소 변경 뒤: 로컬 전 인스턴스를 비우고 세대 번호를 올려 다른 워커에 알린다.

    세대 표가 없는 저장소에서는 번호 올리기가 조용히 실패하고 로컬 삭제만 남는다
    (그 경우에도 기본 5초, 설정 상한 60초 안에 재해석된다).
    """

    invalidate_everywhere(user_id=user_id)
    from .member_grade_access import invalidate_pc_tool_limits

    invalidate_pc_tool_limits(user_id)
    try:
        await generation.D1WorkerCacheGenerationStore(db).bump(_SCOPE)
    except Exception as exc:  # noqa: BLE001 - 신호 실패가 변경 자체를 되돌리지 않는다
        log_swallowed_failure(
            _log, event="session_identity_cache",
            stage="invalidate_for_target_change_bump", exc=exc)


class SessionIdentityCache:
    """세션 해시 → (만료, 등급, 사용자 id, 세대 번호) 짧은 캐시."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._entries: dict[str, tuple[float, str, str, int | None]] = {}
        self._inflight: dict[str, asyncio.Task] = {}
        self._epoch = 0
        _LIVE_CACHES.add(self)

    async def get_or_load(
        self,
        *,
        request: Any,
        session_material: str,
        user_id: str,
        loader: Callable[[], Awaitable[Any]],
    ) -> Any:
        ttl = ttl_seconds()
        if ttl <= 0:
            return await loader()
        store = generation.store_for_request(request)
        try:
            current = (await generation.read_current_strict(store, _SCOPE)
                       if store is not None else None)
        except Exception:  # noqa: BLE001 - 세대 조회 실패 시 닫힌 쪽으로 간다
            _log.warning(
                "session identity generation read failed; resolving fresh",
                exc_info=True)
            return await loader()
        key = "grade:" + _hash_key(session_material)
        now = self._clock()
        entry = self._entries.get(key)
        if entry is not None and entry[0] > now and entry[2] == user_id:
            if generation.is_stale(entry[3], current) or (
                    entry[3] is None and isinstance(current, int)):
                # 다른 워커가 무효화했다: 낡은 답을 버리고 다시 해석한다.
                self._entries.pop(key, None)
            else:
                return entry[1]
        elif entry is not None:
            self._entries.pop(key, None)
        task = self._inflight.get(key)
        if task is None:
            stamp = current
            epoch = self._epoch
            task = asyncio.create_task(
                self._load(key, user_id, loader, epoch, ttl, stamp))

            def _finished(done: asyncio.Task) -> None:
                if self._inflight.get(key) is done:
                    self._inflight.pop(key, None)
                if not done.cancelled():
                    done.exception()

            self._inflight[key] = task
            task.add_done_callback(_finished)
        return await asyncio.shield(task)

    async def _load(self, key: str, user_id: str, loader, epoch: int,
                    ttl: float, stamp: int | None) -> Any:
        value = await loader()
        if self._epoch == epoch and value is not None:
            self._entries[key] = (self._clock() + ttl, value, user_id, stamp)
        return value

    def pop(self, session_material: str) -> None:
        self._entries.pop("grade:" + _hash_key(session_material), None)

    def invalidate(self, *, user_id: str | None = None,
                   session_id: str | None = None) -> None:
        """한 사용자(또는 한 세션)의 항목을 즉시 버린다. 둘 다 없으면 전부 버린다.

        진행 중인 해석은 세대(epoch) 때문에 완료 뒤에도 항목을 다시 채우지 못한다.
        """

        self._epoch += 1
        self._inflight.clear()
        if session_id:
            self._entries.pop("grade:" + _hash_key(session_id), None)
        if user_id:
            for key in [k for k, entry in self._entries.items()
                        if entry[2] == user_id]:
                self._entries.pop(key, None)
        if not user_id and not session_id:
            self._entries.clear()


#: 프로세스 공용 인스턴스. 앱 단위 캐시가 없는 호출(시험 대역 등)이 쓴다.
SHARED_CACHE = SessionIdentityCache()


def cache_for_request(request: Any) -> SessionIdentityCache:
    """이 요청 앱의 캐시. 앱 조립이 붙인 것이 없으면 공용 인스턴스로 물러난다."""

    state = getattr(getattr(request, "app", None), "state", None)
    cache = getattr(state, "session_identity_cache", None)
    return cache if isinstance(cache, SessionIdentityCache) else SHARED_CACHE


async def invalidate_session_identity(
    request: Any = None,
    *,
    user_id: str | None = None,
    session_id: str | None = None,
    share: bool = False,
    confirm_generation: bool = False,
) -> None:
    """이 프로세스의 항목을 지우고, ``share``면 세대 번호를 올려 다른 워커에도 알린다.

    ``confirm_generation``이면 태스크로 미루지 않고 지금 확정한다(#9671 키 폐기
    경로). 로컬 삭제는 어느 경우에도 이 함수 안에서 먼저 끝난다.
    """

    cache = cache_for_request(request) if request is not None else SHARED_CACHE
    cache.invalidate(user_id=user_id, session_id=session_id)
    from .member_grade_access import invalidate_pc_tool_limits

    invalidate_pc_tool_limits(user_id)
    if share:
        store = (generation.store_for_request(request)
                 if request is not None else generation.current_request_store())
        if confirm_generation:
            await generation.bump_confirmed(store, (_SCOPE,))
        else:
            generation.bump_soon(store, (_SCOPE,))
