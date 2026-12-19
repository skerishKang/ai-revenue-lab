"""#9679 관리자 지표 읽기 API: 일간 카운터 숫자를 날짜별로 돌려준다.

읽기만 한다. 새 기록 표는 만들지 않고, 사용자·세션·테넌트 참조는
집계에서 완전히 뺀다. 가입만 가입자 표의 가입 시각으로 세며
(전 기간 누적), 나머지는 이미 쌓인 일간 카운터에서 읽는다.

카운터가 처음 쌓인 날짜보다 앞선 날은 0이 아니라 null(기록 없음)로
구분한다. 비용·토큰은 돌려주지 않는다.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse

from .central_model_control_routes import _central_admin
from .d1_rows import rows_from_result
from .feature_usage import kst_day

_NO_STORE = {
    "Cache-Control": "private, no-store, max-age=0",
    "Pragma": "no-cache",
    "X-Content-Type-Options": "nosniff",
}

_DEFAULT_DAYS = 14  # tier-limit-keep: 3 지표 조회 기본 구간(일), 등급 한도 아님
_MAX_DAYS = 365  # tier-limit-keep: 3 지표 조회 최대 구간(일), 등급 한도 아님
_DAYS_PATTERN = re.compile(r"\d{1,3}\Z")

_ERROR_FEATURES = (
    "error_model_stall", "error_provider_failure",
    "error_http_4xx", "error_http_5xx",
)
_FEATURE_KEYS = (
    "web_search_ok", "web_search_failed", "web_search_zero",
    "auto_continuation", "claw_run",
    "util_speech", "util_sns", "util_meeting", "util_pdfmd",
    "util_quote", "util_excel", "pc_no_response",
)


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse(
        {"ok": False, "error": {"code": code}},
        status_code=status, headers=_NO_STORE,
    )


def _parse_days(request: Request) -> int | None:
    params = request.query_params
    for key in params:
        if key != "days":
            return None
    raw = params.get("days")
    if raw is None:
        return _DEFAULT_DAYS
    if not _DAYS_PATTERN.match(raw):
        return None
    days = int(raw)
    if not 1 <= days <= _MAX_DAYS:
        return None
    return days


def _rows(result: Any) -> list[dict[str, Any]]:
    # 운영 호스트의 로컬 SQLite 컴포저는 run() 결과를 딕트로 돌려주고
    # 클라우드 D1은 객체로 돌려준다. 두 모양을 모두 공용 정규화로 읽어야
    # 호스트에서 쿼리 결과가 빈 목록으로 떨어지지 않는다.
    return [dict(row) for row in rows_from_result(result)]


def _as_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _window_days(end_day: str, count: int) -> list[str]:
    end = date.fromisoformat(end_day)
    return [(end - timedelta(days=offset)).isoformat()
            for offset in range(count - 1, -1, -1)]


async def admin_metrics(request: Request) -> JSONResponse:
    denied = await _central_admin(request)
    if denied is not None:
        return denied
    days_count = _parse_days(request)
    if days_count is None:
        return _error(400, "admin_metrics_invalid_request")
    db = getattr(request.app.state, "account_data_db", None)
    if db is None:
        return _error(503, "admin_metrics_unavailable")

    generated_day = kst_day()
    days = _window_days(generated_day, days_count)
    start_day = days[0]

    signup_rows = _rows(await db.prepare(
        "SELECT date(created_at, '+9 hours') AS d, COUNT(*) AS c FROM users "
        "WHERE created_at IS NOT NULL GROUP BY d"
    ).bind().run())
    # 누적 가입자는 화면 구간이 아니라 회원 표 전체에서 센다. 구간 밖 가입
    # 날짜의 행이 빠지거나 가입 시각이 없는 행이 있어도 마지막 날의 누적은
    # 실제 회원 수와 맞아야 한다.
    member_total_row = await db.prepare(
        "SELECT COUNT(*) AS n FROM users"
    ).bind().first()
    member_total = _as_int(member_total_row.get("n")) if member_total_row else 0
    feature_rows = _rows(await db.prepare(
        "SELECT day, feature, count FROM feature_usage_daily WHERE day >= ?"
    ).bind(start_day).run())
    feature_first = _rows(await db.prepare(
        "SELECT feature, MIN(day) AS f FROM feature_usage_daily GROUP BY feature"
    ).bind().run())
    ai_rows = _rows(await db.prepare(
        "SELECT day, SUM(calls) AS c FROM ai_usage_daily WHERE day >= ? GROUP BY day"
    ).bind(start_day).run())
    ai_first_row = await db.prepare(
        "SELECT MIN(day) AS f FROM ai_usage_daily"
    ).bind().first()
    ai_first = ai_first_row.get("f") if ai_first_row else None

    signup_by_day = {row["d"]: _as_int(row["c"]) for row in signup_rows if row.get("d")}
    feature_by_day: dict[str, dict[str, int]] = {}
    for row in feature_rows:
        feature_by_day.setdefault(row["day"], {})[row["feature"]] = _as_int(row["count"])
    ai_by_day = {row["day"]: _as_int(row["c"]) for row in ai_rows}
    first_seen: dict[str, str | None] = {}
    for row in feature_first:
        value = row.get("f")
        first_seen[row["feature"]] = value if isinstance(value, str) else None

    def _available(name: str, day: str, first: str | None) -> bool:
        return first is not None and day >= first

    # 가입은 카운터 시작보다 앞선 날도 실제 가입 수를 센다. 마지막 날의
    # 누적은 회원 표 전체 수와 같아야 하므로 구간 밖 행으로 맞춰 둔다.
    known_signups = sum(signup_by_day.values())
    total = sum(c for d, c in signup_by_day.items() if d < start_day)
    total += max(0, member_total - known_signups)
    entries: list[dict[str, Any]] = []
    for day in days:
        new_signups = signup_by_day.get(day, 0)
        total += new_signups
        day_features = feature_by_day.get(day, {})
        features: dict[str, int | None] = {}
        for name in _FEATURE_KEYS:
            first = first_seen.get(name)
            features[name] = (
                _as_int(day_features.get(name, 0)) if _available(name, day, first) else None
            )
        errors: dict[str, int | None] = {}
        for name in _ERROR_FEATURES:
            first = first_seen.get(name)
            errors[name] = (
                _as_int(day_features.get(name, 0)) if _available(name, day, first) else None
            )
        error_firsts = [first_seen.get(name) for name in _ERROR_FEATURES]
        error_firsts = [f for f in error_firsts if f is not None]
        errors_started = min(error_firsts) if error_firsts else None
        if errors_started is not None and day >= errors_started:
            failed = sum(_as_int(day_features.get(name, 0)) for name in _ERROR_FEATURES)
        else:
            failed = None
        active_first = first_seen.get("active_users")
        entries.append({
            "day": day,
            "signups_new": new_signups,
            "signups_total": total,
            "active_users": (
                _as_int(day_features.get("active_users", 0))
                if _available("active_users", day, active_first) else None
            ),
            "ai_calls_ok": (
                _as_int(ai_by_day.get(day, 0))
                if ai_first is not None and day >= ai_first else None
            ),
            "ai_calls_failed": failed,
            "errors": errors,
            "features": features,
        })

    def _sum_or_none(rows: list[dict[str, Any]], key: str) -> int | None:
        values = [row[key] for row in rows if row[key] is not None]
        return sum(values) if values else None

    last_7d = entries[-7:]
    active_values = [row["active_users"] for row in last_7d if row["active_users"] is not None]
    today_row = entries[-1]
    summary = {
        "today": {
            "signups_new": today_row["signups_new"],
            "signups_total": today_row["signups_total"],
            "active_users": today_row["active_users"],
            "ai_calls_ok": today_row["ai_calls_ok"],
            "ai_calls_failed": today_row["ai_calls_failed"],
        },
        "last_7d": {
            "signups_new": sum(row["signups_new"] for row in last_7d),
            "signups_total": last_7d[-1]["signups_total"],
            "active_users": max(active_values) if active_values else None,
            "ai_calls_ok": _sum_or_none(last_7d, "ai_calls_ok"),
            "ai_calls_failed": _sum_or_none(last_7d, "ai_calls_failed"),
        },
    }

    error_totals: dict[str, int] = {}
    for name in _ERROR_FEATURES:
        total_for = sum(
            row["errors"][name] for row in entries if row["errors"][name] is not None
        )
        if total_for > 0:
            error_totals[name] = total_for
    top_errors = [
        {"code": code, "count": total_for}
        for code, total_for in sorted(
            error_totals.items(), key=lambda item: (-item[1], item[0])
        )[:5]  # tier-limit-keep: 3 상위 오류 코드 5개만 반환
    ]

    available_from: dict[str, Any] = {
        "features": {
            name: first_seen.get(name)
            for name in (*_FEATURE_KEYS, "active_users", *_ERROR_FEATURES)
        },
        "ai_calls": ai_first if isinstance(ai_first, str) else None,
    }

    return JSONResponse(
        {
            "ok": True,
            "days": days_count,
            "days_count": days_count,
            "generated_day": generated_day,
            "available_from": available_from,
            "summary": summary,
            "days": entries,
            "top_errors": top_errors,
        },
        headers=_NO_STORE,
    )
