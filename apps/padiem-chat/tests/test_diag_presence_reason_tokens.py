"""Diagnostics for device_offline: the reason tokens exist and carry no values.

The tokens are log lines only. These tests check that the facts come out right for
each receipt shape, that no line carries a device id, account, token, secret or
path, that the beat summary counts what happened each minute, and that the recorder
still writes exactly what it wrote before.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.mesh_presence_diagnostics import (
    LOAD_FAILED, LOAD_NO_STORE, LOAD_OK, BeatTrace, gate_verdict,
    log_display_judgement, log_gate_offline, presence_facts, short_id,
)
from app.mcp_device_selection import device_id6
from app.oracle_mesh_presence import _record_mesh_presence

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
DEVICE = "fixturedevice00000000000000000000000000000000000000gZbmfi$D62t1"
LOG_NAME = "padiem_chat.diagnostics"


def _iso(seconds_ago: float) -> str:
    return (NOW - timedelta(seconds=seconds_ago)).isoformat().replace("+00:00", "Z")


def _row(**changes):
    row = {"device_id": DEVICE, "connected": True, "received_at": _iso(30),
           "source": "mesh", "credential_generation": None,
           "account_refs": ["acct-fixture-secret-7731"]}
    row.update(changes)
    return row


def _facts(row, load=LOAD_OK):
    return presence_facts(row, load=load, device_id=DEVICE, now=NOW)


def test_short_id_is_the_refusal_line_id6_for_every_shape():
    for value in (DEVICE, "node//" + DEVICE, "id@domain.example", "a/b/" + DEVICE, "", None, "x$y"):
        assert short_id(value) == device_id6(value)
    assert short_id(DEVICE) == "iD62t1"


@pytest.mark.parametrize("load, row, expected", [
    (LOAD_FAILED, None, {"row": "failed"}),
    (LOAD_NO_STORE, None, {"row": "no_store"}),
    (LOAD_OK, None, {"row": "missing"}),
    (LOAD_OK, "not-a-mapping", {"row": "unreadable"}),
])
def test_missing_and_unreadable_receipts_say_so_and_nothing_more(load, row, expected):
    facts = _facts(row, load=load)
    assert facts["row"] == expected["row"]
    assert {facts[k] for k in ("key", "age", "source", "connected", "generation")} == {"na"}


def test_a_fresh_mesh_receipt_reads_present_match_mesh_yes_none():
    assert _facts(_row()) == {"row": "present", "key": "match", "age": "within_third",
                              "source": "mesh", "connected": "yes", "generation": "none"}


def test_a_broker_receipt_with_a_generation_is_visible_as_such():
    facts = _facts(_row(source="broker", credential_generation=77, connected=False))
    assert facts["source"] == "broker" and facts["generation"] == "set" and facts["connected"] == "no"


def test_key_mismatch_and_unknown_source_are_named():
    assert _facts(_row(device_id="someone-else"))["key"] == "miss"
    assert _facts(_row(source="surprise"))["source"] == "other"
    assert _facts(_row(source=None))["source"] == "other"


@pytest.mark.parametrize("seconds_ago, bucket", [
    (60, "within_third"), (61, "within_two_thirds"), (120, "within_two_thirds"),
    (121, "within_limit"), (180, "within_limit"), (181, "over_limit"), (-5, "future"),
])
def test_age_buckets_follow_the_gate_limit(seconds_ago, bucket):
    assert _facts(_row(received_at=_iso(seconds_ago)))["age"] == bucket


def test_an_unparsable_time_is_unparsed_not_fresh():
    assert _facts(_row(received_at="not a time"))["age"] == "unparsed"


def test_gate_verdict_follows_the_execution_rule_exactly():
    assert gate_verdict(None, device_id=DEVICE, now=NOW) is None
    assert gate_verdict(_row(device_id="other"), device_id=DEVICE, now=NOW) is None
    assert gate_verdict(_row(), device_id=DEVICE, now=NOW) is True
    # The execution rule takes mesh-only receipts; a broker receipt reads offline to the gate.
    assert gate_verdict(_row(source="broker", credential_generation=5), device_id=DEVICE, now=NOW) is False


def test_gate_and_display_lines_carry_facts_and_no_values(caplog):
    caplog.set_level(logging.WARNING, logger=LOG_NAME)
    row = _row(source="broker", credential_generation=77, received_at=_iso(400))
    log_gate_offline(device_id=DEVICE, load=LOAD_OK, row=row, now=NOW, online=False, auto_switched=False)
    log_display_judgement(device_id=DEVICE, load=LOAD_OK, row=row, now=NOW, display=True)
    lines = [r.getMessage() for r in caplog.records if r.name == LOG_NAME]
    assert len(lines) == 2
    gate, display = lines
    assert gate.startswith("pc_gate_presence verdict=offline auto_switched=no id6=iD62t1 ")
    assert "age=over_limit" in gate and "source=broker" in gate and "generation=set" in gate
    assert display.startswith("pc_devices_presence display=online gate=offline id6=iD62t1 ")
    for line in lines:
        for secret in (DEVICE, "fixturedevice", "gZbmfi", "acct-fixture", "secret", "77", "/", "\\", "C:", "token"):
            assert secret not in line, secret


def _minute(second: int) -> float:
    return datetime(2026, 11, 30, 12, 5, second, tzinfo=timezone.utc).timestamp()


def test_the_minute_summary_counts_each_minute_and_rolls_over(caplog):
    caplog.set_level(logging.WARNING, logger=LOG_NAME)
    now = [_minute(1)]
    trace = BeatTrace(clock=lambda: now[0])
    trace.poll_done(12.4)
    trace.beat("recorded", ["written", "written", "unmapped"], 3.2)
    now[0] = _minute(20)
    trace.poll_done(40.0)
    trace.beat("absent", [], 0.0)
    trace.refused("oracle_mesh_unconfigured")
    assert not [r for r in caplog.records if r.name == LOG_NAME]
    now[0] = _minute(1) + 60
    trace.poll_done(5.0)
    lines = [r.getMessage() for r in caplog.records if r.name == LOG_NAME]
    assert len(lines) == 1
    assert lines[0] == ("oracle_mesh_beat_minute minute=2026-11-30T12:05Z polls=2 absent=1 recorded=1 "
                        "error=0 outcomes=unmapped:1,written:2 refused=oracle_mesh_unconfigured:1 "
                        "beat_ms_max=3 poll_ms_max=40")
    trace.flush()
    lines = [r.getMessage() for r in caplog.records if r.name == LOG_NAME]
    assert len(lines) == 2 and lines[1].startswith("oracle_mesh_beat_minute minute=2026-11-30T12:06Z polls=1 ")


def test_an_empty_minute_is_not_written(caplog):
    caplog.set_level(logging.WARNING, logger=LOG_NAME)
    trace = BeatTrace(clock=lambda: _minute(1))
    trace.flush()
    assert not [r for r in caplog.records if r.name == LOG_NAME]


class _Store:
    def __init__(self):
        self.calls = []

    async def upsert(self, **arguments):
        self.calls.append(arguments)


class _Source:
    def device_scope(self, *, device_id):
        if device_id == "mapped-node":
            return {"device_id": DEVICE, "account_ref": "acct-fixture-secret-7731"}
        return None


@pytest.mark.asyncio
async def test_the_recorder_still_writes_the_same_rows_and_now_reports_outcomes():
    store = _Store()
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        mesh_device_presence_store=store, mesh_presence_generation_resolver=None,
        pc_device_pairing_store=None,
    )))
    entries = [{"device_id": "mapped-node", "connected": True},
               {"device_id": "unmapped-node", "connected": False}]
    outcomes = await _record_mesh_presence(request, _Source(), entries)
    assert outcomes == ["written", "unmapped"]
    assert len(store.calls) == 1
    call = store.calls[0]
    assert call["device_id"] == DEVICE and call["connected"] is True and call["source"] == "mesh"
    assert call["credential_generation"] is None and call["account_refs"] == ["acct-fixture-secret-7731"]


def test_a_refused_poll_and_an_empty_beat_reach_the_minute_summary_without_the_secret(caplog):
    import asyncio
    from types import SimpleNamespace

    from app import oracle_mesh_poll as poll
    from _support.mesh_online_projection import POLL_SECRET, _PollRequest, _PresenceStore, _poll_state

    caplog.set_level(logging.WARNING, logger=LOG_NAME)
    state = _poll_state(_PresenceStore())

    async def nothing_pending(**_kwargs):
        return None

    async def never_claimed(**_kwargs):
        raise AssertionError("an empty queue is never claimed")

    state.history_store = SimpleNamespace(
        oldest_pending_oracle_mesh_dispatch=nothing_pending,
        claim_oracle_mesh_dispatch=never_claimed,
    )
    state.oracle_mesh_beat_trace = BeatTrace(clock=lambda: _minute(1))
    refused = _PollRequest({}, state, secret="not-the-channel-secret")
    empty = _PollRequest({}, state, secret=POLL_SECRET)

    async def run():
        return (await poll.oracle_mesh_read_poll(refused)).status_code, \
            (await poll.oracle_mesh_read_poll(empty)).status_code

    assert asyncio.run(run()) == (403, 200)
    state.oracle_mesh_beat_trace.flush()
    lines = [r.getMessage() for r in caplog.records if r.name == LOG_NAME]
    assert len(lines) == 1, lines
    line = lines[0]
    assert " polls=2 " in line and " absent=1 " in line and " beat_ms_max=" in line
    assert " refused=oracle_mesh_channel_rejected:1 " in line
    assert POLL_SECRET not in line
