"""#9679 2단계: 기능 사용 일간 카운터(숫자만 적재한다).

표는 ``feature_usage_daily`` 하나다. 칸은 한국 날짜·기능 이름·개수뿐이며
사용자 id·세션·대화 내용·질문 문구는 어디에도 넣지 않는다. 올리기는 한 문장
upsert라 동시 요청이 서로의 증가를 잃지 않는다.

기록 실패는 사용자 요청을 실패로 만들지 않는다. 저장소 오류는 기능 이름만
담은 로그 한 줄로 남기고 삼킨다(이미 끝난 로컬 처리는 되돌리지 않는다).
"""

from __future__ import annotations

import logging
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
