"""#9679 지표 읽기 API: 일별 숫자만 돌려준다(식별값·본문 없음).

카운터가 생기기 전 날짜는 0이 아니라 기록 없음(null)으로 구분한다.
가입은 가입자 표의 가입 시각으로 세므로 카운터 시작보다 앞선 날도
실제 가입 수가 나온다.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from app.auth import SESSION_COOKIE, create_session_token
from app.config import Settings
from app.d1_sqlite import SqliteD1 as HostSqliteD1
from app.d1_sqlite import connect as host_connect
from app.feature_usage import kst_day
from app.history import D1HistoryStore
from app.main import create_app

from _support.b66_conversation_isolation import D1Sqlite, OTHER_OWNER, OWNER, setup_database

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"
ORIGIN = "https://chat.test"
VIEWER = "usr_" + "c" * 32
BASE_USERS = 3  # OWNER, OTHER_OWNER, VIEWER 자리로 T-20에 심는다.


def _day(offset: int) -> str:
    today = datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=9))).date()
    return (today + timedelta(days=offset)).isoformat()


def _kst_noon_utc(day: str) -> str:
    return f"{day}T03:00:00.000Z"


def _seed(db):
    for name in ("163_feature_usage_daily.sql", "164_active_user_daily.sql",
                 "166_ai_usage_daily.sql"):
        db.executescript((MIGRATIONS / name).read_text(encoding="utf-8"))
    db.execute("UPDATE users SET created_at=? WHERE id IN (?, ?)",
               (_kst_noon_utc(_day(-20)), OWNER, OTHER_OWNER))
    db.execute(
        "INSERT INTO users(id,auth_provider,provider_subject,email,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?)",
        (VIEWER, "google", VIEWER, "viewer-metrics-secret@example.test",
         _kst_noon_utc(_day(-20)), _kst_noon_utc(_day(-20))),
    )
    seed_users = {-10: 2, -3: 1, -1: 3, 0: 1}
    for offset, count in seed_users.items():
        for index in range(count):
            uid = f"metrics-seed-{offset}-{index}"
            db.execute(
                "INSERT INTO users(id,auth_provider,provider_subject,email,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?)",
                (uid, "google", uid, f"{uid}@example.test",
                 _kst_noon_utc(_day(offset)), _kst_noon_utc(_day(offset))),
            )
    features = [
        (-3, "active_users", 5), (-1, "active_users", 7), (0, "active_users", 9),
        (-10, "web_search_ok", 100), (-1, "web_search_ok", 3),
        (-1, "web_search_failed", 1), (-1, "web_search_zero", 2),
        (-1, "auto_continuation", 4), (0, "util_pdfmd", 2),
        (-1, "error_http_5xx", 6), (-1, "error_model_stall", 2),
        (0, "error_provider_failure", 1), (-1, "pc_no_response", 3),
    ]
    for offset, feature, count in features:
        db.execute("INSERT INTO feature_usage_daily(day,feature,count) VALUES (?,?,?)",
                   (_day(offset), feature, count))
    ai_rows = [
        (-3, "max", "chat", 10), (-1, "free", "chat", 5),
        (-1, "max", "claw", 7), (0, "max", "chat", 20),
    ]
    for offset, tier, work_type, calls in ai_rows:
        db.execute(
            "INSERT INTO ai_usage_daily(day,tier,work_type,calls,input_tokens,output_tokens) "
            "VALUES (?,?,?,?,0,0)", (_day(offset), tier, work_type, calls))
    db.commit()


def _client(user):
    db = setup_database()
    _seed(db)
    settings = Settings.from_values(
        runtime_mode="mock", auth_mode="password", public_base_url=ORIGIN,
        session_secret="test-metrics-session-signing-key-0123456789")
    app = create_app(settings=settings, history_store=D1HistoryStore(D1Sqlite(db)))
    app.state.account_data_db = D1Sqlite(db)

    async def admin(*, user_id):
        return user_id == OWNER

    async def role_for(user_id):
        return "VIEW_ONLY" if user_id == VIEWER else None

    app.state.central_model_admin_authorizer = SimpleNamespace(is_global_model_admin=admin)
    app.state.platform_admin_role_store = SimpleNamespace(role_for=role_for)
    token = create_session_token(settings, user, canonical_session_id=f"session-metrics-{user}")
    return TestClient(app, cookies={SESSION_COOKIE: token}, raise_server_exceptions=False)


@pytest.fixture()
def admin_client():
    return _client(OWNER)


def _by_day(payload):
    return {row["day"]: row for row in payload["days"]}


def test_daily_numbers_and_record_absence(admin_client):
    response = admin_client.get("/api/admin/metrics")
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["days_count"] == 14
    days = _by_day(payload)
    assert payload["days"][0]["day"] == _day(-13)
    assert payload["days"][-1]["day"] == _day(0)
    assert payload["generated_day"] == kst_day()

    start = days[_day(-13)]
    assert start["signups_new"] == 0
    assert start["signups_total"] == BASE_USERS
    assert start["active_users"] is None
    assert start["ai_calls_ok"] is None
    assert start["ai_calls_failed"] is None
    assert start["features"]["pc_no_response"] is None

    minus10 = days[_day(-10)]
    assert minus10["signups_new"] == 2
    assert minus10["signups_total"] == BASE_USERS + 2
    assert minus10["features"]["web_search_ok"] == 100
    assert minus10["active_users"] is None

    minus3 = days[_day(-3)]
    assert minus3["signups_new"] == 1
    assert minus3["signups_total"] == BASE_USERS + 3
    assert minus3["active_users"] == 5
    assert minus3["ai_calls_ok"] == 10
    assert minus3["ai_calls_failed"] is None
    assert minus3["features"]["web_search_ok"] == 0

    minus1 = days[_day(-1)]
    assert minus1["signups_new"] == 3
    assert minus1["signups_total"] == BASE_USERS + 6
    assert minus1["active_users"] == 7
    assert minus1["ai_calls_ok"] == 12
    assert minus1["ai_calls_failed"] == 8
    assert minus1["features"]["web_search_ok"] == 3
    assert minus1["features"]["web_search_failed"] == 1
    assert minus1["features"]["web_search_zero"] == 2
    # 지운 기능의 지난 숫자는 표에 남아 있고, 화면은 그 숫자를 읽지 않은 채 열린다.
    assert "auto_continuation" not in minus1["features"]
    assert minus1["features"]["pc_no_response"] == 3
    assert minus1["features"]["util_pdfmd"] is None
    assert minus1["errors"] == {"error_model_stall": 2, "error_provider_failure": None,
                                  "error_http_4xx": None, "error_http_5xx": 6}

    today = days[_day(0)]
    assert today["signups_new"] == 1
    assert today["signups_total"] == BASE_USERS + 7
    assert today["active_users"] == 9
    assert today["ai_calls_ok"] == 20
    assert today["ai_calls_failed"] == 1
    assert today["features"]["pc_no_response"] == 0
    assert today["features"]["util_pdfmd"] == 2

    assert payload["top_errors"] == [
        {"code": "error_http_5xx", "count": 6},
        {"code": "error_model_stall", "count": 2},
        {"code": "error_provider_failure", "count": 1},
    ]
    assert payload["summary"]["today"]["signups_new"] == 1
    assert payload["summary"]["last_7d"]["signups_new"] == 5
    assert payload["summary"]["last_7d"]["active_users"] == 9
    assert payload["summary"]["last_7d"]["ai_calls_ok"] == 42
    assert payload["summary"]["last_7d"]["ai_calls_failed"] == 9


def test_response_has_no_identity_or_body(admin_client):
    text = admin_client.get("/api/admin/metrics").text
    assert "metrics-seed-" not in text
    assert "example.test" not in text
    assert VIEWER not in text
    assert OWNER not in text


def test_non_admin_forbidden_and_anonymous_unauthorized():
    member = _client(OTHER_OWNER)
    denied = member.get("/api/admin/metrics")
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "global_model_admin_forbidden"
    anon = _client(OTHER_OWNER)
    anon.cookies.clear()
    assert anon.get("/api/admin/metrics").status_code == 401


def test_view_only_admin_can_read():
    viewer = _client(VIEWER)
    response = viewer.get("/api/admin/metrics?days=7")
    assert response.status_code == 200
    assert response.json()["days_count"] == 7
    assert response.json()["days"][0]["day"] == _day(-6)


@pytest.mark.parametrize("query,expected", [
    ("days=7", 7), ("days=1", 1), ("days=365", 365),
])
def test_days_window(admin_client, query, expected):
    payload = admin_client.get(f"/api/admin/metrics?{query}").json()
    assert payload["days_count"] == expected
    assert len(payload["days"]) == expected


@pytest.mark.parametrize("query", ["days=0", "days=366", "days=abc", "days=-1", "foo=1"])
def test_days_invalid(admin_client, query):
    response = admin_client.get(f"/api/admin/metrics?{query}")
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "admin_metrics_invalid_request"


def test_host_sqlite_binding_returns_numbers_and_real_total():
    """운영 호스트의 로컬 SQLite 컴포저(SqliteD1)에서도 같은 숫자가 나와야 한다.

    이 컴포저는 run() 결과를 딕트로 돌려주므로, 객체 속성만 읽는 판독은
    전부 빈 목록으로 떨어진다. 누적 가입자는 회원 표 전체 수와 같아야 한다.
    """
    db = host_connect(":memory:")
    for name in ("001_auth_history.sql", "163_feature_usage_daily.sql",
                 "164_active_user_daily.sql", "166_ai_usage_daily.sql"):
        db.executescript((MIGRATIONS / name).read_text(encoding="utf-8"))
    db.execute(
        "INSERT INTO users(id,auth_provider,provider_subject,email,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?)",
        (OWNER, "google", OWNER, OWNER + "@example.com",
         _kst_noon_utc(_day(-20)), _kst_noon_utc(_day(-20))),
    )
    for index in range(2):
        db.execute(
            "INSERT INTO users(id,auth_provider,provider_subject,email,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?)",
            (f"host-seed-{index}", "google", f"host-seed-{index}",
             f"host-seed-{index}@example.test",
             _kst_noon_utc(_day(-1)), _kst_noon_utc(_day(-1))),
        )
    db.execute("INSERT INTO feature_usage_daily(day,feature,count) VALUES (?,?,?)",
               (_day(-1), "active_users", 4))
    db.execute("INSERT INTO feature_usage_daily(day,feature,count) VALUES (?,?,?)",
               (_day(0), "active_users", 6))
    db.execute(
        "INSERT INTO ai_usage_daily(day,tier,work_type,calls,input_tokens,output_tokens) "
        "VALUES (?,?,?,?,0,0)", (_day(0), "max", "chat", 11))
    db.commit()

    settings = Settings.from_values(
        runtime_mode="mock", auth_mode="password", public_base_url=ORIGIN,
        session_secret="test-metrics-session-signing-key-0123456789")
    app = create_app(settings=settings, history_store=D1HistoryStore(D1Sqlite(db)))
    app.state.account_data_db = HostSqliteD1(db)

    async def admin(*, user_id):
        return user_id == OWNER

    app.state.central_model_admin_authorizer = SimpleNamespace(is_global_model_admin=admin)
    token = create_session_token(
        settings, OWNER, canonical_session_id="session-metrics-host")
    client = TestClient(app, cookies={SESSION_COOKIE: token}, raise_server_exceptions=False)
    response = client.get("/api/admin/metrics")
    assert response.status_code == 200
    payload = response.json()
    days = _by_day(payload)

    member_total = db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    assert member_total == 3
    assert days[_day(0)]["signups_total"] == member_total
    assert payload["summary"]["today"]["signups_total"] == member_total
    assert days[_day(-1)]["signups_new"] == 2
    assert days[_day(-1)]["active_users"] == 4
    assert days[_day(0)]["active_users"] == 6
    assert days[_day(0)]["ai_calls_ok"] == 11
    assert days[_day(-13)]["active_users"] is None
    assert days[_day(-2)]["active_users"] is None
