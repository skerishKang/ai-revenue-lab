"""#9679 2단계: 기능 사용 일간 카운터(숫자만 적재한다).

표는 ``feature_usage_daily`` 하나다. 칸은 한국 날짜·기능 이름·개수뿐이며
사용자 id·세션·대화 내용·질문 문구는 어디에도 넣지 않는다. 올리기는 한 문장
upsert라 동시 요청이 서로의 증가를 잃지 않는다.

기록 실패는 사용자 요청을 실패로 만들지 않는다. 저장소 오류는 기능 이름만
담은 로그 한 줄로 남기고 삼킨다(이미 끝난 로컬 처리는 되돌리지 않는다).

#9679 3단계(일간 접속자)는 같은 표의 ``active_users``로 센다. 사용자 아이디는
그날만 쓰는 비밀값으로 해시해 그날 해시 집합에만 넣고, 처음 보는 해시일 때만
1 올린다. 지난 날의 해시 집합과 비밀값 행은 날짜가 바뀌면 지운다.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

_log = logging.getLogger(__name__)

_KST = timezone(timedelta(hours=9))

TABLE = "feature_usage_daily"

#: 웹 검색 제공자 호출 결과. 성공과 실패를 따로 센다.
WEB_SEARCH_OK = "web_search_ok"
WEB_SEARCH_FAILED = "web_search_failed"
#: 자동 이어가기가 실제로 발동한 횟수(#9659의 이어가기 고리).
AUTO_CONTINUATION = "auto_continuation"
#: Claw 작업 실행이 시작된 횟수.
CLAW_RUN = "claw_run"
#: 신규 가입이 완료된 횟수(#9679). 가입자 행이 지워져도 일별 추이는 남는다.
SIGNUP = "signup"
#: 그날 처음 인증을 확인한 로그인 사용자 수(#9679). 해시 집합으로 중복을 막는다.
ACTIVE_USERS = "active_users"

#: 유틸 생성 요청의 고정 범위. 채팅 요청의 선언 범위(speech·sns·meeting)와
#: 별도 유틸(pdfmd·quote·excel)을 그대로 따른다.
UTIL_SCOPES = ("speech", "sns", "meeting", "pdfmd", "quote", "excel")


def util_feature(scope: str) -> str:
    return f"util_{scope}"


FEATURES = frozenset({
    WEB_SEARCH_OK,
    WEB_SEARCH_FAILED,
    AUTO_CONTINUATION,
    CLAW_RUN,
    SIGNUP,
    ACTIVE_USERS,
    *(util_feature(scope) for scope in UTIL_SCOPES),
})


def kst_day(moment: datetime | None = None) -> str:
    """한국 날짜(YYYY-MM-DD). 시각을 주지 않으면 지금(UTC)을 한국 날짜로 본다."""

    now = moment if moment is not None else datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(_KST).date().isoformat()


async def record_feature_usage(
    db: Any, feature: str, *, now: datetime | None = None
) -> None:
    """기능 이름 하나를 오늘 자리에 1 올린다. 실패해도 예외를 올리지 않는다."""

    if db is None or feature not in FEATURES:
        return
    try:
        await db.prepare(
            f"INSERT INTO {TABLE} (day, feature, count) VALUES (?, ?, 1) "
            "ON CONFLICT(day, feature) DO UPDATE SET count = count + 1"
        ).bind(kst_day(now), feature).run()
    except Exception:  # noqa: BLE001 - 기록 실패가 요청을 실패로 만들지 않는다
        _log.warning("feature usage record failed feature=%s", feature)


def recorder_for_db(db: Any) -> Callable[[str], Awaitable[None]] | None:
    """저장소에 묶인 기록 콜백. 저장소가 없으면 None(기록하지 않는다)."""

    if db is None:
        return None

    async def record(feature: str) -> None:
        await record_feature_usage(db, feature)

    return record


async def record_for_request(request: Any, feature: str) -> None:
    """이 요청 앱의 저장소에 기능 이름 하나를 올린다. 실패해도 예외 없음."""

    state = getattr(getattr(request, "app", None), "state", None)
    await record_feature_usage(getattr(state, "account_data_db", None), feature)


async def record_util_for_request(request: Any, util_scope: str | None) -> None:
    """선언된 유틸 범위가 있을 때만 그 유틸 기록을 올린다."""

    if util_scope is not None:
        await record_for_request(request, util_feature(util_scope))


def _daily_user_hash(secret_hex: str, user_ref: str) -> str:
    """그날 비밀값으로 만든 사용자 해시. 원문 아이디는 저장하지 않는다."""

    return hmac.new(
        bytes.fromhex(secret_hex), user_ref.encode("utf-8"), hashlib.sha256
    ).hexdigest()


async def record_active_user(
    db: Any, user_ref: str | None, *, now: datetime | None = None
) -> None:
    """로그인 사용자를 오늘 해시 집합에 넣고 처음일 때만 오늘 접속 수를 1 올린다.

    비밀값은 그날 행 하나만 저장소에 남고, 지난 날 비밀값 행과 해시 행은 그날이
    바뀌는 첫 기록에서 함께 지운다. 실패해도 예외를 올리지 않는다.
    """

    if db is None or not isinstance(user_ref, str) or not user_ref:
        return
    try:
        day = kst_day(now)
        secret_row = await db.prepare(
            "SELECT secret FROM active_user_day_secrets WHERE day = ?"
        ).bind(day).first()
        if secret_row is None:
            await db.prepare(
                "DELETE FROM active_user_day_secrets WHERE day < ?"
            ).bind(day).run()
            await db.prepare(
                "DELETE FROM active_user_hashes WHERE day < ?"
            ).bind(day).run()
            await db.prepare(
                "INSERT INTO active_user_day_secrets (day, secret) VALUES (?, ?) "
                "ON CONFLICT(day) DO NOTHING"
            ).bind(day, secrets.token_hex(32)).run()
            secret_row = await db.prepare(
                "SELECT secret FROM active_user_day_secrets WHERE day = ?"
            ).bind(day).first()
        if secret_row is None:
            return
        user_hash = _daily_user_hash(secret_row["secret"], user_ref)
        inserted = await db.prepare(
            "INSERT INTO active_user_hashes (day, user_hash) VALUES (?, ?) "
            "ON CONFLICT(day, user_hash) DO NOTHING RETURNING user_hash"
        ).bind(day, user_hash).first()
        if inserted is None:
            return
        await record_feature_usage(db, ACTIVE_USERS, now=now)
    except Exception:  # noqa: BLE001 - 기록 실패가 로그인·화면을 막지 않는다
        _log.warning("active user record failed feature=%s", ACTIVE_USERS)


async def record_active_user_for_request(request: Any, user_ref: str | None) -> None:
    """이 요청 앱의 저장소에 로그인 사용자의 오늘 접속을 기록한다. 예외 없음."""

    state = getattr(getattr(request, "app", None), "state", None)
    await record_active_user(getattr(state, "account_data_db", None), user_ref)
