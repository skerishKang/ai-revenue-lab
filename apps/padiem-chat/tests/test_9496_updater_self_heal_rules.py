"""#9496: the decisions of the updater self-heal lane that need no I/O.

Each test pins one edge of the exception: what counts as a defect, who may be healed,
how many tries a PC gets, and that the command is the one pinned repository command.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.pc_helper_auto_update import SELF_HEAL_SWITCH, self_heal_enabled
from app.pc_helper_install import install_command
from app.pc_helper_registration import SOURCE_SHA256, is_fixed_system_refresh_command, registration_command
from app.pc_updater_self_heal import (
    MAX_ATTEMPTS, NOT_APPLICABLE, RETRY_AFTER, admit_self_heal, attempt_key, attempt_keys,
    authorize_self_heal, evidence, lane_for, plan_attempt, project_view,
)

NOW = datetime(2026, 12, 6, 9, 0, tzinfo=timezone.utc)
DEVICE = "node//plain-fixture"
UID = "usr_owner"
HEAL = {SELF_HEAL_SWITCH: "1"}
LINK = {"link_id": "pcl_plain", "user_id": UID, "mesh_node_id": DEVICE, "state": "active", "paused_at": None}
PREF = {"link_id": "pcl_plain", "mesh_node_id": DEVICE, "auto_helper_update": 1}
OLD = "c" * 64


def _report(**state):
    base = {"helper_status_present": True, "helper_sha256": "b" * 64, "updater_source_present": True,
            "updater_source_sha256": OLD, "updater_task_present": True}
    return {"device_id": DEVICE, "received_at": NOW.isoformat(), "state": {**base, **state}}


def _facts(**over):
    base = dict(env=HEAL, device_id=DEVICE, unmanaged=True, accounts=[UID], links=[dict(LINK)],
                preferences=[dict(PREF)], online=True)
    return {**base, **over}


def _attempt(ordinal, *, outcome="registration_failed", stopped=True, reason="stopped_contact_or_unknown",
             age=timedelta(hours=2)):
    return {"ordinal": ordinal, "stopped": stopped, "reason": reason, "outcome": outcome,
            "in_flight": not stopped and reason.startswith("reserved:"), "updated_at": NOW - age}


def test_the_switch_is_off_unless_set_and_is_its_own_switch():
    for env in ({}, {SELF_HEAL_SWITCH: ""}, {SELF_HEAL_SWITCH: "0"}, {SELF_HEAL_SWITCH: "off"},
                {"PADIEM_PC_HELPER_AUTO_UPDATE_ENABLED": "1", "PADIEM_PC_HELPER_AUTO_INSTALL_ENABLED": "1"}):
        assert self_heal_enabled(env) is False
        owner, link, reason = authorize_self_heal(**_facts(env=env))
        assert (owner, link, reason) == (None, None, "switch_off")
    assert all(self_heal_enabled({SELF_HEAL_SWITCH: value}) for value in ("1", "true", "ON"))


@pytest.mark.parametrize(("state", "expected"), [
    ({}, "defect"),  # a different digest from the pinned one
    ({"updater_source_sha256": SOURCE_SHA256}, "current"),
    ({"updater_source_sha256": SOURCE_SHA256, "updater_task_present": False}, "defect"),
    ({"updater_source_sha256": SOURCE_SHA256, "updater_task_present": None}, "unknown"),
    ({"updater_source_present": False, "updater_source_sha256": None}, "defect"),
    ({"updater_source_sha256": None, "updater_source_present": None, "updater_task_present": None}, "unknown"),
    ({"helper_status_present": False}, "not_installed"),
])
def test_what_a_stored_report_says_about_the_updater(state, expected):
    assert evidence(_report(**state), DEVICE) == expected


def test_a_missing_foreign_or_empty_report_is_unknown_never_a_defect():
    assert evidence(None, DEVICE) == "unknown"
    assert evidence({}, DEVICE) == "unknown"
    assert evidence({**_report(), "device_id": "node//other"}, DEVICE) == "unknown"
    assert evidence({"device_id": DEVICE, "state": "x"}, DEVICE) == "unknown"


@pytest.mark.parametrize(("over", "reason"), [
    ({"unmanaged": False}, "managed_pc"),
    ({"unmanaged": None}, "managed_pc"),
    ({"device_id": "0123456789abcdef0123456789abcdef"}, "device_unverified"),
    ({"device_id": "pd-0123abcd"}, "device_unverified"),
    ({"accounts": []}, "owner_missing"),
    ({"accounts": None}, "owner_missing"),
    ({"accounts": [UID, "usr_second"]}, "owner_ambiguous"),
    ({"links": []}, "link_missing"),
    ({"links": [{**LINK, "paused_at": "2026-12-05T00:00:00Z"}]}, "link_missing"),
    ({"links": [{**LINK, "state": "revoked"}]}, "link_missing"),
    ({"links": [{**LINK, "user_id": "usr_second"}]}, "link_missing"),
    ({"links": [LINK, LINK]}, "link_missing"),
    ({"preferences": []}, "owner_setting_missing"),
    ({"preferences": [{**PREF, "link_id": "pcl_other"}]}, "owner_setting_missing"),
    ({"preferences": [{**PREF, "mesh_node_id": "node//other"}]}, "owner_setting_missing"),
    ({"preferences": [{**PREF, "auto_helper_update": True}]}, "owner_setting_invalid"),
    ({"preferences": [{**PREF, "auto_helper_update": 2}]}, "owner_setting_invalid"),
    ({"preferences": [{**PREF, "auto_helper_update": 0}]}, "owner_auto_update_off"),
    ({"online": False}, "offline"),
    ({"online": None}, "offline"),
])
def test_only_an_unmanaged_online_pc_with_one_owner_and_updates_on_is_healed(over, reason):
    assert authorize_self_heal(**_facts(**over)) == (None, None, reason)
    intent, why = admit_self_heal(**_facts(**over), observation=_report(), ordinal=1, verified_at=None)
    assert intent is None and why == reason


def test_the_authorised_owner_is_the_links_owner_without_any_managed_mark():
    link = {k: v for k, v in LINK.items() if k not in ("managed_at", "managed_by")}
    assert "managed_at" not in link
    assert authorize_self_heal(**_facts(links=[link])) == (UID, "pcl_plain", None)


def test_a_report_decides_whether_a_pc_is_worth_sending_to_and_nothing_more():
    proof = NOW - timedelta(days=1)
    seen = lambda report, verified=False: admit_self_heal(  # noqa: E731
        **_facts(), observation=report, ordinal=1, verified_at=proof if verified else None)
    assert seen(_report())[0] is not None  # a drifted digest
    assert seen(None)[0] is not None  # never reported: the PC reads itself back
    assert seen(_report(updater_source_sha256=SOURCE_SHA256)) == (None, "already_current")
    assert seen(_report(helper_status_present=False)) == (None, "helper_not_installed")
    # Nothing known and a repair already proven for this pin: no second blind send.
    assert seen(None, True) == (None, "already_verified")
    assert seen(_report(updater_source_sha256=None, updater_source_present=None,
                        updater_task_present=None), True) == (None, "already_verified")
    # A defect shown again by a report taken after the proven repair is sent again (the budget bounds it) ...
    assert seen(_report(), True)[0] is not None
    # ... while a report taken before the proof says nothing about the PC as it is now.
    older = {**_report(), "received_at": (proof - timedelta(hours=1)).isoformat()}
    assert seen(older, True) == (None, "already_verified")
    assert evidence(older, DEVICE, newer_than=proof) == "unknown"
    assert evidence({**older, "received_at": None}, DEVICE, newer_than=proof) == "unknown"
    assert evidence(older, DEVICE) == "defect"


def test_the_intent_is_the_one_pinned_command_whatever_the_report_carries():
    hostile = "c" * 10 + "';calc.exe;'" + "d" * 10
    intent, _ = admit_self_heal(**_facts(), observation=_report(updater_source_sha256=hostile),
                                ordinal=2, verified_at=None)
    assert intent is not None
    assert intent.command == registration_command()
    assert hostile not in intent.command and DEVICE not in intent.command and UID not in intent.command
    assert (intent.action, intent.registration_sha256, intent.release_sha256) == (
        "refresh", SOURCE_SHA256, SOURCE_SHA256)
    assert intent.source_sha256 == attempt_key(2) and intent.source_sha256 != SOURCE_SHA256
    assert is_fixed_system_refresh_command(intent.command, user_mode=False)


def test_the_command_pins_exactly_one_hash_and_one_address_and_nothing_can_be_added():
    command = registration_command()
    assert command.count(SOURCE_SHA256) >= 1
    variants = (command + " ", command + ";calc", command.replace(SOURCE_SHA256, "e" * 64),
                command.replace("-Register", "-Register -Force"), command[:-1],
                install_command({"version": "0.3.0-rc6", "sha256": "a" * 64,
                                 "download_url": "https://downloads.padiem.net/pc-helper/0.3.0-rc6/padiem-user-helper.exe",
                                 "min_supported_version": "0.3.0-rc1"}),
                "Get-Process", "")
    for variant in variants:
        assert is_fixed_system_refresh_command(variant, user_mode=False) is False
    assert is_fixed_system_refresh_command(command, user_mode=True) is False
    assert is_fixed_system_refresh_command(command, user_mode=None) is False


def test_each_retry_is_its_own_attempt_key_and_a_new_pin_is_a_new_budget():
    keys = attempt_keys()
    assert len(keys) == len(set(keys)) == MAX_ATTEMPTS
    assert SOURCE_SHA256 not in keys
    assert all(len(key) == 64 and key == key.lower() for key in keys)
    assert [lane_for(key).ordinal for key in keys] == list(range(1, MAX_ATTEMPTS + 1))
    assert lane_for(SOURCE_SHA256) is None and lane_for("x") is None and lane_for(None) is None
    assert set(attempt_keys("f" * 64)).isdisjoint(keys)


def test_only_a_final_failure_alerts_and_a_retry_does_not():
    first, last = lane_for(attempt_key(1)), lane_for(attempt_key(MAX_ATTEMPTS))
    assert first.alerts("registration_failed") is False
    assert first.alerts("receipt_timeout") is False
    assert all(first.alerts(word) for word in NOT_APPLICABLE)
    assert last.alerts("registration_failed") is True
    assert last.alerts("verified") is False and first.alerts("verified") is False
    assert first.prefix == "helper_self_heal_"
    assert first.detail() == {"lane": "updater_self_heal", "source_sha256": SOURCE_SHA256, "attempt": 1}


@pytest.mark.parametrize(("history", "expected"), [
    ([], (1, None)),
    ([_attempt(1, stopped=False, reason="reserved:" + "a" * 32, outcome=None)], (None, "in_flight")),
    ([_attempt(1, age=RETRY_AFTER - timedelta(minutes=1))], (None, "retry_waits")),
    ([_attempt(1, age=RETRY_AFTER)], (2, None)),
    ([_attempt(1, outcome="verified"), _attempt(2, age=timedelta(days=1))], (3, None)),
    ([_attempt(1, outcome="receipt_timeout")], (2, None)),
    ([_attempt(1, outcome="status_missing")], (None, "reinstall_required")),
    ([_attempt(1, outcome="system_denied")], (None, "reinstall_required")),
    ([_attempt(MAX_ATTEMPTS)], (None, "attempts_exhausted")),
    ([_attempt(2, stopped=False, reason="retryable_precontact", outcome="precontact_refused")], (2, None)),
    ([_attempt(1), _attempt(2, stopped=False, reason="reserved:" + "b" * 32, outcome=None)], (None, "in_flight")),
])
def test_the_retry_budget_and_spacing(history, expected):
    assert plan_attempt(history, now=NOW) == expected


def test_an_unreadable_time_never_opens_an_early_retry():
    row = _attempt(1)
    row["updated_at"] = None
    assert plan_attempt([row], now=NOW) == (None, "retry_waits")


def test_no_ordinal_beyond_the_budget_ever_becomes_an_intent():
    for ordinal in (0, MAX_ATTEMPTS + 1, -1, None, True, "1"):
        intent, reason = admit_self_heal(**_facts(), observation=_report(), ordinal=ordinal, verified_at=None)
        assert intent is None and reason == "attempts_exhausted"


@pytest.mark.parametrize(("history", "report", "waiting", "expected"), [
    ([], _report(), None, {"action": "pending", "reason": "self_heal_pending"}),
    ([], _report(), "offline", {"action": "pending", "reason": "offline"}),
    ([], _report(), "Bad Token!", {"action": "pending", "reason": "self_heal_pending"}),
    ([_attempt(1, stopped=False, reason="reserved:" + "a" * 32, outcome=None)], _report(),
     None, {"action": "queued", "reason": "awaiting_receipt"}),
    ([_attempt(1, outcome="verified")], _report(updater_source_sha256=SOURCE_SHA256),
     None, {"action": "skipped", "reason": "already_current"}),
    ([_attempt(1, outcome="verified")], None, None, {"action": "updated", "reason": "registered"}),
    # A report taken before the proof does not undo it.
    ([_attempt(1, outcome="verified", age=timedelta(minutes=5))],
     {**_report(), "received_at": (NOW - timedelta(hours=1)).isoformat()}, None,
     {"action": "updated", "reason": "registered"}),
    ([_attempt(1, outcome="registration_failed")], _report(), None,
     {"action": "failed", "reason": "registration_failed", "retry": "scheduled"}),
    ([_attempt(MAX_ATTEMPTS, outcome="updater_running")], _report(), None,
     {"action": "failed", "reason": "updater_running", "retry": "exhausted"}),
    ([_attempt(1, outcome="status_missing")], None, None,
     {"action": "reinstall_required", "reason": "status_missing"}),
    ([_attempt(1, outcome=None)], _report(), None,
     {"action": "failed", "reason": "dispatch_unconfirmed", "retry": "scheduled"}),
    ([_attempt(1, outcome="Not A Token")], _report(), None,
     {"action": "failed", "reason": "dispatch_unconfirmed", "retry": "scheduled"}),
    ([_attempt(1, outcome="verified")], _report(), None, {"action": "pending", "reason": "self_heal_pending"}),
    ([_attempt(MAX_ATTEMPTS, outcome="verified")], _report(), None,
     {"action": "failed", "reason": "attempts_exhausted", "retry": "exhausted"}),
    ([], _report(helper_status_present=False), None, {"action": "reinstall_required", "reason": "status_missing"}),
])
def test_the_admin_column_projection(history, report, waiting, expected):
    assert project_view(history, report, DEVICE, waiting) == expected
