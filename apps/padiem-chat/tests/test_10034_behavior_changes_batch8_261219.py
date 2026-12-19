"""#10034 8차 후속: 삼킴 3곳의 동작 정리.

1. member_grade_access: 저장소 등급 조회 예외는 기록하고 503
   `member_grade_unavailable`로 답한다. 유료 회원을 기본 등급으로 강등하지
   않는다. mock 런타임의 max는 worker_config가 남긴 mock_reason 표시(live
   deadman 강등·Worker 런타임 바인딩 없음)가 없을 때만 켜진다.
2. pc_presence_instant._confirm: 저장된 관측 첫 읽기 실패는 "확인 못 함"이며
   다음 읽기 값을 변경으로 오인해 확인 성공으로 넘어가지 않는다.
3. pc_presence_instant._refresh: 쓰기 예외는 기록 한 줄만 남기고 같은 False를
   반환한다.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from types import SimpleNamespace

from app import member_grade_access as mga
from app import pc_presence_instant as instant
from app.model_policy import (
    bind_verified_member_grade,
    current_verified_member_grade,
)
from app.config import (
    MOCK_REASON_LIVE_DEADMAN,
    MOCK_REASON_RUNTIME_BINDING_MISSING,
    Settings,
)
from app.worker_config import apply_live_deadman_switch, settings_from_worker_bindings

SECRET = "fixture-message-must-not-leak"
UID = "usr_" + "a" * 32
DEVICE = "node//memberpc@Dd2cdFixture"
NOW = datetime.now(timezone.utc)


def _records(caplog, logger):
    return [record for record in caplog.records if record.name == logger.name]


def _only_entry(caplog, logger, *, event, stage):
    records = _records(caplog, logger)
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    message = records[0].getMessage()
    assert SECRET not in message
    entry = json.loads(message)
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert (entry["event"], entry["stage"], entry["exception"]) == (
        event, stage, "RuntimeError")
    assert entry["at"]
    return entry


# --- 1. member_grade_access: lookup failure is 503, never a silent free ----------


class _MemberStore:
    def __init__(self, *, record=None, error=None):
        self.record = record
        self.error = error

    async def runtime_access(self, user_id):
        if self.error is not None:
            raise self.error
        return self.record


def _grade_request(store, *, runtime_mode="production", **settings_extra):
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(
            b66_member_admin_store=store,
            settings=SimpleNamespace(runtime_mode=runtime_mode, **settings_extra),
        )),
        cookies={},
        state=SimpleNamespace(),
        path_params={},
    )


def test_grade_lookup_failure_answers_503_and_logs_once(caplog):
    request = _grade_request(_MemberStore(error=RuntimeError(SECRET)))
    with caplog.at_level(logging.WARNING, logger=mga._log.name):
        response = asyncio.run(mga.verified_member_grade(request, UID))
    assert isinstance(response, mga.JSONResponse)
    assert response.status_code == 503
    payload = json.loads(response.body)
    assert payload == {"error": {
        "code": "member_grade_unavailable",
        "message": "잠시 후 다시 시도해 주세요",
    }}
    entry = _only_entry(
        caplog, mga._log, event="member_grade_access",
        stage="resolve_member_grade_runtime_access")
    assert entry["at"].endswith(":runtime_access")


def test_grade_lookup_failure_denies_selected_tier_with_503(caplog):
    request = _grade_request(_MemberStore(error=RuntimeError(SECRET)))
    with caplog.at_level(logging.WARNING, logger=mga._log.name):
        denial = asyncio.run(mga.selected_grade_denial(request, UID, "free"))
    assert denial is not None and denial.status_code == 503
    assert json.loads(denial.body)["error"]["code"] == "member_grade_unavailable"
    _only_entry(
        caplog, mga._log, event="member_grade_access",
        stage="resolve_member_grade_runtime_access")


def test_paid_member_is_not_downgraded_to_free_on_lookup_failure(caplog):
    previous = current_verified_member_grade()
    bind_verified_member_grade("pro")
    try:
        request = _grade_request(_MemberStore(error=RuntimeError(SECRET)))
        with caplog.at_level(logging.WARNING, logger=mga._log.name):
            response = asyncio.run(mga.verified_member_grade(request, UID))
        assert response.status_code == 503
        assert current_verified_member_grade() == "pro"
        assert current_verified_member_grade() != "free"
    finally:
        bind_verified_member_grade(previous)


def test_grade_lookup_normal_returns_original_grade_without_log(caplog):
    request = _grade_request(_MemberStore(record={"status": "approved", "tier": "PRO"}))
    with caplog.at_level(logging.WARNING, logger=mga._log.name):
        grade = asyncio.run(mga.verified_member_grade(request, UID))
    assert grade == "pro"
    assert _records(caplog, mga._log) == []


def _settings_request(store, settings):
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(
            b66_member_admin_store=store, settings=settings)),
        cookies={},
        state=SimpleNamespace(),
        path_params={},
    )


def _deployment_settings(**extra):
    return dict(
        auth_mode="password", public_base_url="https://chat.example.test",
        session_secret="fixture-session-secret-not-a-real-value-00",
        quota_salt="fixture-quota-salt-not-a-real-value-0000000000", **extra)


def test_deadman_downgraded_worker_settings_give_free_to_unrecorded_user():
    effective = apply_live_deadman_switch(Settings.from_values(
        runtime_mode="b14", b14_base_url="https://b14.example.test",
        live_enabled="false", **_deployment_settings()))
    assert effective.runtime_mode == "mock"
    assert effective.mock_reason == MOCK_REASON_LIVE_DEADMAN
    request = _settings_request(_MemberStore(record=None), effective)
    assert asyncio.run(mga.verified_member_grade(request, UID)) == "free"


def test_missing_runtime_binding_worker_settings_give_free_to_unrecorded_user():
    settings = settings_from_worker_bindings({})
    assert settings.runtime_mode == "mock"
    assert settings.mock_reason == MOCK_REASON_RUNTIME_BINDING_MISSING
    request = _settings_request(_MemberStore(record=None), settings)
    assert asyncio.run(mga.verified_member_grade(request, UID)) == "free"


def test_downgraded_mock_still_honours_a_recorded_member_grade():
    effective = apply_live_deadman_switch(Settings.from_values(
        runtime_mode="b14", b14_base_url="https://b14.example.test",
        live_enabled="false", **_deployment_settings()))
    request = _settings_request(
        _MemberStore(record={"status": "approved", "tier": "PLUS"}), effective)
    assert asyncio.run(mga.verified_member_grade(request, UID)) == "plus"


def test_unmarked_mock_test_double_keeps_max_even_with_deployment_like_settings():
    plain = Settings.from_values(runtime_mode="mock", **_deployment_settings())
    assert plain.mock_reason is None
    request = _settings_request(_MemberStore(record=None), plain)
    assert asyncio.run(mga.verified_member_grade(request, UID)) == "max"
    assert asyncio.run(mga.verified_member_grade(
        _grade_request(_MemberStore(record=None), runtime_mode="mock"), UID)) == "max"


def test_armed_b14_and_non_mock_runtime_never_get_max_from_missing_grade():
    armed = apply_live_deadman_switch(Settings.from_values(
        runtime_mode="b14", b14_base_url="https://b14.example.test",
        live_enabled="true", **_deployment_settings()))
    assert armed.runtime_mode == "b14" and armed.mock_reason is None
    request = _settings_request(_MemberStore(record=None), armed)
    assert asyncio.run(mga.verified_member_grade(request, UID)) == "free"


# --- 2. pc_presence_instant._confirm: first stored read failure is not confirmed ----


class _Clock:
    def __init__(self):
        self.seconds = 100.0

    def monotonic(self):
        return self.seconds

    async def sleep(self, seconds):
        self.seconds += seconds


def test_presence_first_stored_read_failure_is_not_confirmed(caplog):
    class _Drive:
        def __init__(self):
            self.reads = 0
            self.asks = 0

        async def request_helper_refresh(self, *, device_id, **_extra):
            self.asks += 1
            return "asked"

        async def load_helper_ready(self, *, device_id, include_versions=False):
            self.reads += 1
            if self.reads == 1:
                raise RuntimeError(SECRET)
            # Old code swallowed the first failure to None and then treated
            # this value as a change.
            return {"received_at": NOW.isoformat()}

    drive = _Drive()
    state = SimpleNamespace(mesh_device_drive_store=drive)
    clock = _Clock()
    with caplog.at_level(logging.WARNING, logger=instant._LOG.name):
        confirmed = asyncio.run(instant._confirm(
            state, DEVICE, now=NOW, budget_seconds=1.0,
            sleep=clock.sleep, monotonic=clock.monotonic,
        ))
    assert confirmed is False
    assert drive.asks == 0
    assert drive.reads == 1
    _only_entry(
        caplog, instant._LOG, event="pc_presence_instant", stage="confirm_reader")


# --- 3. pc_presence_instant._refresh: write failure logs one line, keeps False ----


def test_presence_refresh_write_failure_logs_one_line_and_returns_false(caplog):
    class _Presence:
        async def load(self, device_id):
            return None

        async def upsert(self, **kwargs):
            raise RuntimeError(SECRET)

    state = SimpleNamespace(mesh_device_presence_store=_Presence())
    with caplog.at_level(logging.WARNING, logger=instant._LOG.name):
        result = asyncio.run(instant._refresh(state, DEVICE, now=NOW))
    assert result is False
    entry = _only_entry(
        caplog, instant._LOG, event="pc_presence_instant", stage="refresh")
    assert entry["at"].endswith(":upsert")
