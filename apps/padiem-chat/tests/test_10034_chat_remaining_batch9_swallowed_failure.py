"""#10034 chat remaining batch 9 (1/2): swallowed failures log kind and place."""
from __future__ import annotations

import json
import logging
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from starlette.routing import Route

from app import app_factory_health_static
from app import claw_automation_push_notification
from app import claw_web_push_sender
from app import d1_sqlite
from app import feedback_routes
from app import local_service_bridge
from app import native_calendar_intent
from app import news_routes
from app import ops_alert_routes
from app import ops_member_routes
from app import push_http_transport
from app import request_telemetry
from app import usage_log_routes
from _support.swallowed_failure_evidence import (
    BODY,
    USER,
    assert_silent,
    broken,
    broken_sync,
    only_entry,
    request_stub,
    returns,
    returns_value,
)


# --- app_factory_health_static.release_sha_of ----------------------------------------

class _BadPath:
    def __fspath__(self):
        raise RuntimeError(BODY)


def test_release_sha_of_failure_logs(caplog):
    log = app_factory_health_static._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        assert app_factory_health_static.release_sha_of(_BadPath()) == "unknown"
    only_entry(caplog, log, event="app_factory_health_static", stage="release_sha_of")


def test_release_sha_of_success_is_silent(caplog):
    log = app_factory_health_static._LOG.name
    module_file = Path(__file__).resolve().parents[1] / "app" / "example.py"
    with caplog.at_level(logging.WARNING, logger=log):
        assert app_factory_health_static.release_sha_of(module_file) == "unknown"
    assert_silent(caplog, log)


# --- d1_sqlite.SqliteD1._file_stamp ---------------------------------------------------

def test_d1_file_stamp_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(d1_sqlite.write_phases, "file_stamp", broken_sync)
    fake = SimpleNamespace(_watched_file="synthetic.db", connection=object())
    log = d1_sqlite._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        assert d1_sqlite.SqliteD1._file_stamp(fake) is None
    only_entry(caplog, log, event="d1_sqlite", stage="_file_stamp")


def test_d1_file_stamp_success_is_silent(monkeypatch, caplog):
    monkeypatch.setattr(d1_sqlite.write_phases, "file_stamp", returns_value("stamp-1"))
    fake = SimpleNamespace(_watched_file="synthetic.db", connection=object())
    log = d1_sqlite._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        assert d1_sqlite.SqliteD1._file_stamp(fake) == "stamp-1"
    assert_silent(caplog, log)


# --- local_service_bridge._colo_of / _connection_reused -------------------------------

class _BadHeaders:
    @property
    def headers(self):
        raise RuntimeError(BODY)


class _BadExtensions:
    @property
    def extensions(self):
        raise RuntimeError(BODY)


def test_colo_of_failure_logs(caplog):
    log = local_service_bridge._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        assert local_service_bridge._colo_of(_BadHeaders()) == "none"
    only_entry(caplog, log, event="local_service_bridge", stage="_colo_of")


def test_colo_of_success_is_silent(caplog):
    log = local_service_bridge._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        assert local_service_bridge._colo_of(
            SimpleNamespace(headers={"cf-ray": "synthetic-ICN"})) == "ICN"
    assert_silent(caplog, log)


def test_connection_reused_failure_logs(caplog):
    log = local_service_bridge._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        assert local_service_bridge._connection_reused(_BadExtensions(), 7) == (
            "unknown", 7)
    only_entry(
        caplog, log, event="local_service_bridge", stage="_connection_reused")


def test_connection_reused_success_is_silent(caplog):
    ssl_object = object()
    stream = SimpleNamespace(get_extra_info=lambda name: ssl_object)
    response = SimpleNamespace(extensions={"network_stream": stream})
    log = local_service_bridge._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        assert local_service_bridge._connection_reused(response, None) == (
            "first", id(ssl_object))
    assert_silent(caplog, log)


# --- native_calendar_intent.parse_native_calendar_intent / _local_iso ----------------

def test_parse_native_calendar_intent_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(native_calendar_intent, "validate_timezone", broken_sync)
    log = native_calendar_intent._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        answer = native_calendar_intent.parse_native_calendar_intent(
            "내일 일정 등록해줘 3시", timezone_name="Asia/Seoul")
    assert answer["op"] == "clarify"
    only_entry(
        caplog, log, event="native_calendar_intent",
        stage="parse_native_calendar_intent")


def test_parse_native_calendar_intent_success_is_silent(monkeypatch, caplog):
    monkeypatch.setattr(native_calendar_intent, "validate_timezone", returns_value(None))
    monkeypatch.setattr(
        native_calendar_intent, "_parse_date",
        returns_value((date(2026, 1, 1), None)))
    monkeypatch.setattr(
        native_calendar_intent, "_time_bounds",
        returns_value(("10:00:00", None)))
    monkeypatch.setattr(
        native_calendar_intent, "_local_iso",
        returns_value("2026-01-01T10:00:00+09:00"))
    log = native_calendar_intent._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        answer = native_calendar_intent.parse_native_calendar_intent(
            "내일 회의 일정 등록해줘 3시", timezone_name="Asia/Seoul")
    assert answer["op"] == "create_appointment"
    assert_silent(caplog, log)


def test_local_iso_failure_logs(caplog):
    log = native_calendar_intent._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        assert native_calendar_intent._local_iso(
            date(2026, 1, 1), "not-a-time", "UTC") is None
    only_entry(
        caplog, log, event="native_calendar_intent", stage="_local_iso",
        exception="ValueError")


def test_local_iso_success_is_silent(caplog):
    log = native_calendar_intent._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        assert native_calendar_intent._local_iso(
            date(2026, 1, 1), "10:00:00", "UTC") == "2026-01-01T10:00:00+00:00"
    assert_silent(caplog, log)


# --- push_http_transport.build_host_push_transport -----------------------------------

def test_build_host_push_transport_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(push_http_transport, "PushHttpTransport", broken_sync)
    log = push_http_transport._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        assert push_http_transport.build_host_push_transport() is None
    only_entry(
        caplog, log, event="push_http_transport",
        stage="build_host_push_transport")


def test_build_host_push_transport_success_is_silent(monkeypatch, caplog):
    sentinel = object()
    monkeypatch.setattr(
        push_http_transport, "PushHttpTransport", returns_value(sentinel))
    log = push_http_transport._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        assert push_http_transport.build_host_push_transport() is sentinel
    assert_silent(caplog, log)


# --- request_telemetry.resolve_route_template / emit_* / _header_value ----------------

def test_resolve_route_template_failure_logs(monkeypatch, caplog):
    route = Route("/broken", lambda request: None)
    monkeypatch.setattr(route, "matches", broken_sync)
    app = SimpleNamespace(routes=[route])
    log = request_telemetry._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        assert request_telemetry.resolve_route_template(
            app, {"type": "http", "path": "/broken"}) == request_telemetry.UNMATCHED_ROUTE
    only_entry(
        caplog, log, event="request_telemetry", stage="resolve_route_template")


def test_resolve_route_template_success_is_silent(caplog):
    route = Route("/ok", lambda request: None, methods=["GET"])
    app = SimpleNamespace(routes=[route])
    scope = {"type": "http", "path": "/ok", "method": "GET", "root_path": "",
             "query_string": b"", "headers": []}
    log = request_telemetry._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        assert request_telemetry.resolve_route_template(app, scope) == "/ok"
    assert_silent(caplog, log)


def test_emit_stage_event_failure_logs(monkeypatch, caplog):
    token = request_telemetry._CURRENT_REQUEST_ID.set("req_" + "a" * 24)
    try:
        monkeypatch.setattr(request_telemetry, "build_stage_event", broken_sync)
        log = request_telemetry._LOG.name
        with caplog.at_level(logging.WARNING, logger=log):
            request_telemetry.emit_stage_event(
                stage="probe", outcome="ok", duration_ms=1.0)
    finally:
        request_telemetry._CURRENT_REQUEST_ID.reset(token)
    only_entry(caplog, log, event="request_telemetry", stage="emit_stage_event")


def test_emit_stage_event_success_is_silent(caplog):
    token = request_telemetry._CURRENT_REQUEST_ID.set("req_" + "a" * 24)
    try:
        log = request_telemetry._LOG.name
        with caplog.at_level(logging.WARNING, logger=log):
            request_telemetry.emit_stage_event(
                stage="probe", outcome="ok", duration_ms=1.0)
    finally:
        request_telemetry._CURRENT_REQUEST_ID.reset(token)
    assert_silent(caplog, log)


def test_emit_turn_summary_failure_logs(monkeypatch, caplog):
    token = request_telemetry._CURRENT_REQUEST_ID.set("req_" + "a" * 24)
    try:
        monkeypatch.setattr(request_telemetry, "default_emitter", broken_sync)
        log = request_telemetry._LOG.name
        with caplog.at_level(logging.WARNING, logger=log):
            request_telemetry.emit_turn_summary(duration_ms=1.0, metrics={})
    finally:
        request_telemetry._CURRENT_REQUEST_ID.reset(token)
    only_entry(caplog, log, event="request_telemetry", stage="emit_turn_summary")


def test_emit_turn_summary_success_is_silent(monkeypatch, caplog):
    emitted = []
    monkeypatch.setattr(request_telemetry, "default_emitter", emitted.append)
    token = request_telemetry._CURRENT_REQUEST_ID.set("req_" + "a" * 24)
    try:
        log = request_telemetry._LOG.name
        with caplog.at_level(logging.WARNING, logger=log):
            request_telemetry.emit_turn_summary(
                duration_ms=1.0, metrics={"b14_attempts": 1})
    finally:
        request_telemetry._CURRENT_REQUEST_ID.reset(token)
    assert len(emitted) == 1
    assert_silent(caplog, log)


class _BadRawHeaders:
    def __iter__(self):
        raise RuntimeError(BODY)


def test_header_value_failure_logs(caplog):
    log = request_telemetry._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        assert request_telemetry._header_value(_BadRawHeaders(), b"x-probe") is None
    only_entry(caplog, log, event="request_telemetry", stage="_header_value")


def test_header_value_success_is_silent(caplog):
    log = request_telemetry._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        assert request_telemetry._header_value(
            [(b"X-Probe", b"value")], b"x-probe") == "value"
    assert_silent(caplog, log)


# --- claw_web_push_sender.WebPushSender.send -----------------------------------------

def _push_subscription():
    return SimpleNamespace(
        endpoint="https://fcm.googleapis.com/synthetic",
        p256dh="synthetic-p256",
        auth="synthetic-auth",
        subscription_id="sub_synthetic",
    )


class _PushTransport:
    def __init__(self, post):
        self.post = post


def test_web_push_send_crypto_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(
        claw_web_push_sender, "push_endpoint_refusal", lambda endpoint: None)
    sender = claw_web_push_sender.WebPushSender(
        authority=object(), crypto_factory=broken_sync, transport=object())
    log = claw_web_push_sender._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        result = _run(sender.send(
            subscription=_push_subscription(), title="t", body="b"))
    assert result.delivered is False and result.reason == "crypto_failed"
    only_entry(
        caplog, log, event="claw_web_push_sender", stage="send_crypto")


def test_web_push_send_transport_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(
        claw_web_push_sender, "push_endpoint_refusal", lambda endpoint: None)
    monkeypatch.setattr(
        claw_web_push_sender, "encrypt_payload", returns(b"encrypted-body"))
    monkeypatch.setattr(
        claw_web_push_sender, "build_vapid_authorization", returns("vapid-proof"))
    sender = claw_web_push_sender.WebPushSender(
        authority=object(), crypto_factory=lambda: object(),
        transport=_PushTransport(broken))
    log = claw_web_push_sender._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        result = _run(sender.send(
            subscription=_push_subscription(), title="t", body="b"))
    assert result.delivered is False and result.reason == "transport_failed"
    only_entry(
        caplog, log, event="claw_web_push_sender", stage="send_transport")


def _assert_web_push_send_success_silent(monkeypatch, caplog):
    monkeypatch.setattr(
        claw_web_push_sender, "push_endpoint_refusal", lambda endpoint: None)
    monkeypatch.setattr(
        claw_web_push_sender, "encrypt_payload", returns(b"encrypted-body"))
    monkeypatch.setattr(
        claw_web_push_sender, "build_vapid_authorization", returns("vapid-proof"))
    sender = claw_web_push_sender.WebPushSender(
        authority=object(), crypto_factory=lambda: object(),
        transport=_PushTransport(returns(SimpleNamespace(status_code=201))))
    log = claw_web_push_sender._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        result = _run(sender.send(
            subscription=_push_subscription(), title="t", body="b"))
    assert result.delivered is True and result.status_code == 201
    assert_silent(caplog, log)


def test_web_push_send_crypto_success_is_silent(monkeypatch, caplog):
    _assert_web_push_send_success_silent(monkeypatch, caplog)


def test_web_push_send_transport_success_is_silent(monkeypatch, caplog):
    _assert_web_push_send_success_silent(monkeypatch, caplog)


def _run(awaitable):
    import asyncio

    return asyncio.run(awaitable)


# --- claw_automation_push_notification.notify_terminal_run ---------------------------

async def test_notify_terminal_run_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(
        claw_automation_push_notification, "deliver_inbox_push", broken)
    log = claw_automation_push_notification._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        outcome = await claw_automation_push_notification.notify_terminal_run(
            push_store=object(), push_sender=object(), workspace_id="ws_1",
            member_id=USER, scope="user", run_status="COMPLETED", created=True)
    assert outcome.state == "failed"
    only_entry(
        caplog, log, event="claw_automation_push_notification",
        stage="notify_terminal_run")


async def test_notify_terminal_run_success_is_silent(monkeypatch, caplog):
    monkeypatch.setattr(
        claw_automation_push_notification, "deliver_inbox_push",
        returns(SimpleNamespace(
            state="delivered", attempted=1, delivered=1, failed=0)))
    log = claw_automation_push_notification._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        outcome = await claw_automation_push_notification.notify_terminal_run(
            push_store=object(), push_sender=object(), workspace_id="ws_1",
            member_id=USER, scope="user", run_status="COMPLETED", created=True)
    assert outcome.state == "delivered"
    assert_silent(caplog, log)


# --- ops_alert_routes.admin_ops_alerts_dispatch --------------------------------------

def _alert_request():
    return request_stub(state=SimpleNamespace(ops_alert_store=object()))


async def test_ops_alert_dispatch_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(ops_alert_routes, "_central_admin", returns(None))
    monkeypatch.setattr(
        ops_alert_routes, "notifier_of",
        lambda state: SimpleNamespace(channels={"email": object()}))
    monkeypatch.setattr(ops_alert_routes, "dispatch_pending_alerts", broken)
    log = ops_alert_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await ops_alert_routes.admin_ops_alerts_dispatch(_alert_request())
    assert response.status_code == 503
    assert json.loads(response.body)["error"]["code"] == "ops_alert_dispatch_failed"
    only_entry(
        caplog, log, event="ops_alert_routes", stage="admin_ops_alerts_dispatch")


async def test_ops_alert_dispatch_success_is_silent(monkeypatch, caplog):
    monkeypatch.setattr(ops_alert_routes, "_central_admin", returns(None))
    monkeypatch.setattr(
        ops_alert_routes, "notifier_of",
        lambda state: SimpleNamespace(channels={"email": object()}))
    monkeypatch.setattr(
        ops_alert_routes, "dispatch_pending_alerts",
        returns({"attempted": 0, "sent": 0}))
    monkeypatch.setattr(ops_alert_routes, "auth_ready", lambda request: False)
    log = ops_alert_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await ops_alert_routes.admin_ops_alerts_dispatch(_alert_request())
    assert response.status_code == 200
    assert_silent(caplog, log)


# --- news_routes.news / news_unread ---------------------------------------------------

def _news_request(store, query_params=None):
    return request_stub(
        state=SimpleNamespace(news_store=store, settings=SimpleNamespace()),
        query_params=query_params or {})


def _patch_news_auth(monkeypatch):
    monkeypatch.setattr(news_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(news_routes, "current_user_id", lambda request: USER)


async def test_news_failure_logs(monkeypatch, caplog):
    _patch_news_auth(monkeypatch)
    store = SimpleNamespace(list_recent=broken)
    log = news_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await news_routes.news(_news_request(store))
    assert response.status_code == 503
    assert json.loads(response.body)["error"]["code"] == "news_unavailable"
    only_entry(caplog, log, event="news_routes", stage="news")


async def test_news_success_is_silent(monkeypatch, caplog):
    _patch_news_auth(monkeypatch)
    row = SimpleNamespace(public=lambda: {"id": "news_1"})
    store = SimpleNamespace(
        list_recent=returns([row]), unread_count=returns(2), mark_seen=returns(None))
    log = news_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await news_routes.news(_news_request(store))
    assert response.status_code == 200
    assert json.loads(response.body)["unread_count"] == 2
    assert_silent(caplog, log)


async def test_news_unread_failure_logs(monkeypatch, caplog):
    _patch_news_auth(monkeypatch)
    store = SimpleNamespace(unread_count=broken)
    log = news_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await news_routes.news_unread(_news_request(store))
    assert response.status_code == 503
    only_entry(caplog, log, event="news_routes", stage="news_unread")


async def test_news_unread_success_is_silent(monkeypatch, caplog):
    _patch_news_auth(monkeypatch)
    store = SimpleNamespace(unread_count=returns(3))
    log = news_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await news_routes.news_unread(_news_request(store))
    assert response.status_code == 200
    assert json.loads(response.body)["unread_count"] == 3
    assert_silent(caplog, log)


# --- usage_log_routes.admin_usage_log -------------------------------------------------

def _counts_request(store):
    return request_stub(state=SimpleNamespace(feedback_store=store))


async def test_admin_usage_log_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(usage_log_routes, "_central_admin", returns(None))
    store = SimpleNamespace(usage_log_counts=broken)
    log = usage_log_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await usage_log_routes.admin_usage_log(_counts_request(store))
    assert response.status_code == 503
    assert json.loads(response.body)["error"]["code"] == "feedback_unavailable"
    only_entry(caplog, log, event="usage_log_routes", stage="admin_usage_log")


async def test_admin_usage_log_success_is_silent(monkeypatch, caplog):
    monkeypatch.setattr(usage_log_routes, "_central_admin", returns(None))
    store = SimpleNamespace(usage_log_counts=returns(
        {"active": 1, "left": 2, "new": 3, "resolved": 4}))
    log = usage_log_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await usage_log_routes.admin_usage_log(_counts_request(store))
    assert response.status_code == 200
    assert json.loads(response.body)["ok"] is True
    assert_silent(caplog, log)


# --- ops_member_routes.admin_ops_audit ------------------------------------------------

async def test_admin_ops_audit_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(ops_member_routes, "_central_admin", returns(None))
    request = request_stub(state=SimpleNamespace(
        ops_audit_store=SimpleNamespace(list_recent=broken)))
    log = ops_member_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await ops_member_routes.admin_ops_audit(request)
    assert response.status_code == 503
    assert json.loads(response.body)["error"]["code"] == "ops_audit_unavailable"
    only_entry(caplog, log, event="ops_member_routes", stage="admin_ops_audit")


async def test_admin_ops_audit_success_is_silent(monkeypatch, caplog):
    monkeypatch.setattr(ops_member_routes, "_central_admin", returns(None))
    request = request_stub(state=SimpleNamespace(
        ops_audit_store=SimpleNamespace(list_recent=returns([]))))
    log = ops_member_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await ops_member_routes.admin_ops_audit(request)
    assert response.status_code == 200
    assert_silent(caplog, log)


# --- feedback_routes._body ------------------------------------------------------------

async def test_feedback_body_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(feedback_routes, "read_bounded_request_body", broken)
    request = request_stub(
        headers={"content-type": "application/json"},
        state=SimpleNamespace(settings=SimpleNamespace()))
    log = feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        value, denied = await feedback_routes._body(request)
    assert value is None and denied.status_code == 400
    only_entry(caplog, log, event="feedback_routes", stage="_body")


async def test_feedback_body_success_is_silent(monkeypatch, caplog):
    monkeypatch.setattr(
        feedback_routes, "read_bounded_request_body", returns(b'{"body":"ok"}'))
    request = request_stub(
        headers={"content-type": "application/json"},
        state=SimpleNamespace(settings=SimpleNamespace()))
    log = feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        value, denied = await feedback_routes._body(request)
    assert value == {"body": "ok"} and denied is None
    assert_silent(caplog, log)


# --- feedback_routes.feedback (GET list) ----------------------------------------------

def _patch_feedback_user(monkeypatch):
    monkeypatch.setattr(feedback_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(feedback_routes, "current_user_id", lambda request: USER)


def _feedback_request(store, *, method="GET", query_params=None, path_params=None):
    return request_stub(
        method=method, query_params=query_params or {}, path_params=path_params or {},
        state=SimpleNamespace(
            settings=SimpleNamespace(), feedback_store=store))


async def test_feedback_list_failure_logs(monkeypatch, caplog):
    _patch_feedback_user(monkeypatch)
    store = SimpleNamespace(list_entries=broken)
    log = feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await feedback_routes.feedback(_feedback_request(store))
    assert response.status_code == 503
    assert json.loads(response.body)["error"]["code"] == "feedback_unavailable"
    only_entry(caplog, log, event="feedback_routes", stage="feedback_list")


async def test_feedback_list_success_is_silent(monkeypatch, caplog):
    _patch_feedback_user(monkeypatch)
    store = SimpleNamespace(
        list_entries=returns(([], None)), unread_count=returns(0),
        unread_replies_count=returns(0), mark_replies_read=returns(None))
    log = feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await feedback_routes.feedback(_feedback_request(store))
    assert response.status_code == 200
    assert json.loads(response.body)["ok"] is True
    assert_silent(caplog, log)
