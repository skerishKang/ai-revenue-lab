"""#9679 2단계 — 기능 사용 일간 카운터 시험.

표(feature_usage_daily)에는 날짜·기능 이름·개수만 들어간다. 각 기능 호출이
그날 개수를 1 올리고, 동시 요청도 잃지 않으며, 기록 저장소 오류가 원래
호출(웹 검색)의 결과를 실패로 만들지 않는지 고정한다.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone

import pytest

from types import SimpleNamespace

from app.feature_usage import (
    ACTIVE_USERS,
    FEATURES,
    WEB_SEARCH_FAILED,
    WEB_SEARCH_OK,
    kst_day,
    record_active_user,
    record_active_user_for_request,
    record_feature_usage,
    record_util_for_request,
    recorder_for_db,
)
from app.grounding import _CoreWebProviderAdapter
from app.harness_tool_rules import fire_auto_continuation
from app.web_tools import WebRuntimeError, WebToolError

from _support.account_isolation_sweep import ThreadSafeSqliteD1, apply_all_migrations


def run(coro):
    return asyncio.run(coro)


def make_db():
    db = ThreadSafeSqliteD1()
    apply_all_migrations(db)
    return db


def counts_by_feature(db, day):
    rows = db.conn.execute(
        "SELECT feature, count FROM feature_usage_daily WHERE day=? ORDER BY feature",
        (day,),
    ).fetchall()
    return {row[0]: row[1] for row in rows}


class ExplodingDb:
    def prepare(self, sql):
        raise RuntimeError("database unavailable")


class OkProvider:
    async def search(self, query, limit=5):
        return []

    async def fetch(self, url):
        raise AssertionError("fetch is not used here")


class FailingProvider:
    async def search(self, query, limit=5):
        raise WebToolError("web_unavailable", "웹이 잠시 응답하지 않습니다.", 502)

    async def fetch(self, url):
        raise AssertionError("fetch is not used here")


class WeirdProvider:
    async def search(self, query, limit=5):
        return "not-a-list"

    async def fetch(self, url):
        raise AssertionError("fetch is not used here")


def test_table_has_only_day_feature_and_count_columns():
    db = make_db()
    columns = [
        row[1] for row in db.conn.execute("PRAGMA table_info(feature_usage_daily)")
    ]
    assert columns == ["day", "feature", "count"]


def test_each_feature_increments_that_days_count_once():
    db = make_db()
    moment = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

    async def scenario():
        for feature in sorted(FEATURES):
            await asyncio.wait_for(
                record_feature_usage(db, feature, now=moment), timeout=5)

    run(scenario())
    assert counts_by_feature(db, "2026-01-01") == {feature: 1 for feature in FEATURES}


def test_two_concurrent_records_increment_twice():
    db = make_db()
    moment = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

    async def scenario():
        await asyncio.wait_for(
            asyncio.gather(
                record_feature_usage(db, WEB_SEARCH_OK, now=moment),
                record_feature_usage(db, WEB_SEARCH_OK, now=moment),
            ),
            timeout=5,
        )
        await record_feature_usage(db, WEB_SEARCH_OK, now=moment)

    run(scenario())
    assert counts_by_feature(db, "2026-01-01") == {WEB_SEARCH_OK: 3}


def test_unknown_feature_is_not_recorded():
    db = make_db()
    moment = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

    async def scenario():
        await record_feature_usage(db, "util_unknown", now=moment)
        await record_feature_usage(db, "usr_0123456789abcdef", now=moment)

    run(scenario())
    assert counts_by_feature(db, "2026-01-01") == {}


def test_kst_day_rolls_over_at_korean_midnight():
    # UTC 15:30은 한국 다음 날 00:30이다.
    assert kst_day(datetime(2026, 1, 1, 15, 30, tzinfo=timezone.utc)) == "2026-01-02"
    assert kst_day(datetime(2026, 1, 1, 14, 30, tzinfo=timezone.utc)) == "2026-01-01"

    db = make_db()

    async def scenario():
        await record_feature_usage(
            db, WEB_SEARCH_OK,
            now=datetime(2026, 1, 1, 15, 30, tzinfo=timezone.utc))

    run(scenario())
    assert counts_by_feature(db, "2026-01-02") == {WEB_SEARCH_OK: 1}
    assert counts_by_feature(db, "2026-01-01") == {}


def test_record_failure_is_swallowed_with_one_log_line(caplog):
    with caplog.at_level(logging.WARNING, logger="app.feature_usage"):
        run(record_feature_usage(ExplodingDb(), WEB_SEARCH_OK))
    messages = [r for r in caplog.records if r.name == "app.feature_usage"]
    assert len(messages) == 1
    assert WEB_SEARCH_OK in messages[0].getMessage()


def test_record_with_no_database_is_a_no_op():
    run(record_feature_usage(None, WEB_SEARCH_OK))
    assert recorder_for_db(None) is None


def test_adapter_records_provider_success_and_failure():
    db = make_db()
    recorder = recorder_for_db(db)
    assert recorder is not None
    today = kst_day()

    async def scenario():
        ok_adapter = _CoreWebProviderAdapter(OkProvider(), recorder)
        assert await ok_adapter.search("질문") == []

        failing_adapter = _CoreWebProviderAdapter(FailingProvider(), recorder)
        with pytest.raises(WebRuntimeError):
            await failing_adapter.search("질문")

        weird_adapter = _CoreWebProviderAdapter(WeirdProvider(), recorder)
        with pytest.raises(WebRuntimeError):
            await weird_adapter.search("질문")

    run(scenario())
    assert counts_by_feature(db, today) == {
        WEB_SEARCH_FAILED: 2,
        WEB_SEARCH_OK: 1,
    }


def test_record_util_for_request_only_records_declared_scope():
    db = make_db()
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(account_data_db=db)))

    async def scenario():
        await record_util_for_request(request, "speech")
        await record_util_for_request(request, None)

    run(scenario())
    assert counts_by_feature(db, kst_day()) == {"util_speech": 1}


def test_fire_auto_continuation_records_and_appends_only_when_fired():
    db = make_db()
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(account_data_db=db)))
    answer_parts = ["답 조각 [turn-status: in-progress] next: 계속"]
    round_messages = [{"role": "user", "content": "질문"}]

    async def scenario():
        done, parts, fired = await fire_auto_continuation(
            request, answer_parts, round_messages,
            round_text="답 조각 [turn-status: in-progress] next: 계속",
            round_fields={"turn_status": "in_progress", "turn_status_detail": "다음 단계"},
            continuations_done=0, may_continue=True)
        assert done == 1
        assert fired is True
        assert parts[1] == "\n\n"
        assert [m["role"] for m in round_messages] == ["user", "assistant", "system"]
        # 발동하지 않는 경우: 횟수·조각·메시지·기록이 모두 그대로다.
        done2, parts2, fired2 = await fire_auto_continuation(
            request, parts, round_messages,
            round_text="끝 [turn-status: complete]",
            round_fields={"turn_status": "complete"},
            continuations_done=done, may_continue=False)
        assert (done2, fired2) == (1, False)
        assert parts2 is parts
        assert len(round_messages) == 3

    run(scenario())
    assert counts_by_feature(db, kst_day()) == {"auto_continuation": 1}


def test_adapter_search_still_succeeds_when_recording_store_fails():
    adapter = _CoreWebProviderAdapter(OkProvider(), recorder_for_db(ExplodingDb()))

    async def scenario():
        return await asyncio.wait_for(adapter.search("질문"), timeout=5)

    assert run(scenario()) == []


def test_password_registration_records_one_signup():
    from app.history_errors import HistoryConflict
    from app.history_store_accounts import AccountStore

    db = make_db()
    store = AccountStore(db)

    async def scenario():
        await store.register_password_user(
            "tester1", "tester1@example.com", "테스터", "hash")
        with pytest.raises(HistoryConflict):
            await store.register_password_user(
                "tester1", "tester1@example.com", "테스터", "hash")

    run(scenario())
    assert counts_by_feature(db, kst_day()) == {"signup": 1}


def test_google_upsert_records_signup_only_when_the_row_is_new():
    from app.history_store_accounts import AccountStore

    db = make_db()
    store = AccountStore(db)

    async def scenario():
        await store.upsert_google_user(
            "subject-1", "first@example.com", "첫째", "")
        await store.upsert_google_user(
            "subject-1", "first@example.com", "첫째", "")

    run(scenario())
    assert counts_by_feature(db, kst_day()) == {"signup": 1}


def test_shared_upsert_records_signup_only_when_the_row_is_new():
    from app.history_store_accounts import AccountStore

    db = make_db()
    store = AccountStore(db)
    user_id = "usr_" + "a" * 32

    async def scenario():
        await store.upsert_shared_user(
            user_id, "sub_abc123", "shared@example.com", "공유", "")
        await store.upsert_shared_user(
            user_id, "sub_abc123", "shared@example.com", "공유", "")

    run(scenario())
    assert counts_by_feature(db, kst_day()) == {"signup": 1}


DAY_ONE = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
DAY_TWO = datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc)


def hash_rows(db, day):
    return [
        row[0]
        for row in db.conn.execute(
            "SELECT user_hash FROM active_user_hashes WHERE day=? ORDER BY user_hash",
            (day,),
        ).fetchall()
    ]


def test_same_user_counts_once_per_day():
    db = make_db()

    async def scenario():
        for _ in range(3):
            await record_active_user(db, "usr_" + "a" * 32, now=DAY_ONE)

    run(scenario())
    assert counts_by_feature(db, "2026-01-01") == {ACTIVE_USERS: 1}
    assert len(hash_rows(db, "2026-01-01")) == 1


def test_distinct_users_each_count_and_concurrent_same_user_counts_once():
    db = make_db()

    async def scenario():
        await asyncio.wait_for(
            asyncio.gather(
                record_active_user(db, "usr_" + "a" * 32, now=DAY_ONE),
                record_active_user(db, "usr_" + "a" * 32, now=DAY_ONE),
                record_active_user(db, "usr_" + "b" * 32, now=DAY_ONE),
            ),
            timeout=5,
        )

    run(scenario())
    assert counts_by_feature(db, "2026-01-01") == {ACTIVE_USERS: 2}
    assert len(hash_rows(db, "2026-01-01")) == 2


def test_user_counts_again_next_day_with_a_new_hash():
    db = make_db()
    user = "usr_" + "a" * 32

    async def scenario():
        await record_active_user(db, user, now=DAY_ONE)
        day_one_hash = hash_rows(db, "2026-01-01")
        await record_active_user(db, user, now=DAY_TWO)
        await record_active_user(db, user, now=DAY_TWO)
        return day_one_hash

    day_one_hash = run(scenario())
    assert counts_by_feature(db, "2026-01-01") == {ACTIVE_USERS: 1}
    assert counts_by_feature(db, "2026-01-02") == {ACTIVE_USERS: 1}
    assert len(day_one_hash) == 1
    assert len(hash_rows(db, "2026-01-02")) == 1
    assert day_one_hash != hash_rows(db, "2026-01-02")


def test_past_day_hashes_and_secret_are_deleted():
    db = make_db()

    async def scenario():
        await record_active_user(db, "usr_" + "a" * 32, now=DAY_ONE)
        await record_active_user(db, "usr_" + "b" * 32, now=DAY_ONE)
        await record_active_user(db, "usr_" + "a" * 32, now=DAY_TWO)

    run(scenario())
    assert hash_rows(db, "2026-01-01") == []
    secrets = db.conn.execute(
        "SELECT day FROM active_user_day_secrets ORDER BY day"
    ).fetchall()
    assert [row[0] for row in secrets] == ["2026-01-02"]


def test_no_raw_user_identity_is_stored():
    import hashlib

    db = make_db()
    user = "usr_dauexample1234567890abcdef"

    async def scenario():
        await record_active_user(db, user, now=DAY_ONE)

    run(scenario())
    dumped = []
    for table in ("feature_usage_daily", "active_user_hashes", "active_user_day_secrets"):
        dumped.extend(
            [tuple(row) for row in db.conn.execute(f"SELECT * FROM {table}").fetchall()]
        )
    serialized = json.dumps(dumped, default=str)
    assert user not in serialized
    assert "dauexample" not in serialized
    stored = hash_rows(db, "2026-01-01")
    assert len(stored) == 1
    assert stored[0] != hashlib.sha256(user.encode("utf-8")).hexdigest()
    assert len(stored[0]) == 64


def test_active_user_record_failure_is_swallowed(caplog):
    with caplog.at_level(logging.WARNING, logger="app.feature_usage"):
        run(record_active_user(ExplodingDb(), "usr_" + "a" * 32, now=DAY_ONE))
    messages = [r for r in caplog.records if r.name == "app.feature_usage"]
    assert len(messages) == 1
    assert ACTIVE_USERS in messages[0].getMessage()


def test_guest_is_not_counted_and_request_seam_records():
    db = make_db()
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(account_data_db=db)))

    async def scenario():
        await record_active_user(db, None, now=DAY_ONE)
        await record_active_user(db, "", now=DAY_ONE)
        await record_active_user_for_request(request, "usr_" + "a" * 32)

    run(scenario())
    assert counts_by_feature(db, "2026-01-01") == {}
    assert counts_by_feature(db, kst_day()) == {ACTIVE_USERS: 1}
