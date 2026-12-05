"""#9378 — the ingress accepts the COM2 server-health kinds for chat/lovetree."""
from __future__ import annotations

from app.ops_alert_delivery import KIND_LABELS, SITE_LABELS, alert_message, alert_title
from app.ops_notify_event import (
    EVENT_KINDS, SERVER_HEALTH_KINDS, SITE_LINKS, authorized, event_target, valid_event,
)


def event(**overrides):
    payload = {
        "site": "chat",
        "kind": "server_health_down",
        "audience": "real",
        "title": "Chat 서버 상태 점검 실패",
        "source_id": "health_" + "a" * 40,
    }
    payload.update(overrides)
    return payload


def test_the_two_server_health_kinds_are_on_the_official_list():
    assert SERVER_HEALTH_KINDS == {"server_health_down", "server_health_recovered"}
    assert SERVER_HEALTH_KINDS <= set(EVENT_KINDS)


def test_server_health_events_are_valid_for_both_servers_only():
    for site in ("chat", "lovetree"):
        for kind in SERVER_HEALTH_KINDS:
            assert valid_event(event(site=site, kind=kind)), (site, kind)
    assert not valid_event(event(site="pc"))
    assert not valid_event(event(site="chat", kind="feedback_new"))
    assert valid_event(event(site="lovetree", kind="feedback_new", title="새 의견"))


def test_the_existing_field_bounds_still_apply():
    assert not valid_event(event(title="x" * 81))
    assert not valid_event(event(title="   "))
    assert not valid_event(event(source_id="health id"))
    assert not valid_event(event(source_id="health_" + "a" * 200))
    assert not valid_event(event(audience="browser"))
    assert not valid_event({**event(), "extra": "field"})


def test_the_chat_key_is_read_under_its_site_name(monkeypatch):
    monkeypatch.setenv("PADIEM_OPS_NOTIFY_KEY_CHAT", "unit-test-placeholder")
    assert authorized("chat", "unit-test-placeholder")
    assert not authorized("chat", "different")
    monkeypatch.delenv("PADIEM_OPS_NOTIFY_KEY_CHAT")
    assert not authorized("chat", "unit-test-placeholder")


def test_the_chat_health_alert_names_the_chat_site_and_its_ops_link():
    entry = {
        "notify_site": "chat",
        "notify_audience": "real",
        "notify_kind": "server_health_down",
        "notify_title": "Chat 서버 상태 점검 실패",
        "notify_source_id": "health_" + "b" * 40,
    }
    title = alert_title(entry)
    message = alert_message(entry, base_url="https://chat.padiem.net")
    assert SITE_LABELS["chat"] == "Chat"
    assert "Chat" in title and KIND_LABELS["server_health_down"] in title
    assert "Chat 서버 상태 점검 실패" in message
    assert SITE_LINKS["chat"] in message
    assert SITE_LINKS["chat"] == "https://chat.padiem.net/admin#ops-inbox"


def test_a_reminder_with_a_new_source_id_gets_its_own_outbox_target():
    first = event_target("chat", "server_health_down", "health_" + "c" * 40)
    second = event_target("chat", "server_health_down", "health_" + "d" * 40)
    assert first.startswith("notify_") and first != second
    assert event_target("chat", "server_health_down", "health_" + "c" * 40) == first
