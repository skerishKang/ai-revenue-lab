"""#25 — a PC job answer distinguishes queued, running and expired."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.pc_dispatch_wait import pc_wait_block, dispatch_expired

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)


def _dispatch(state="pending", claimed=False, seconds=540.0, **extra):
    row = {
        "state": state,
        "claimed": claimed,
        "expires_at": (NOW + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
    }
    row.update(extra)
    return row


def test_a_queued_job_says_how_long_it_has_left_and_nothing_it_cannot_know():
    wait = pc_wait_block(_dispatch(), now=NOW)
    assert wait["state"] == "queued"
    assert wait["expires_in_seconds"] == 540
    assert wait["position"] is None and wait["queue_size"] is None
    assert wait["eta_seconds"] is None
    assert wait["ask_user"] is False


def test_queue_facts_are_used_only_when_the_queue_answered():
    wait = pc_wait_block(_dispatch(), queue={"position": 2, "queue_size": 3, "eta_seconds": 5}, now=NOW)
    assert (wait["position"], wait["queue_size"], wait["eta_seconds"]) == (2, 3, 5)
    assert wait["ask_user"] is False
    long_wait = pc_wait_block(_dispatch(), queue={"position": 9, "queue_size": 12, "eta_seconds": 90}, now=NOW)
    assert long_wait["ask_user"] is True


def test_a_claimed_job_is_running():
    wait = pc_wait_block(_dispatch(claimed=True), now=NOW)
    assert wait["state"] == "running"


def test_an_expired_job_is_not_a_wait_any_more():
    row = _dispatch(seconds=-1)
    assert dispatch_expired(row, now=NOW) is True
    wait = pc_wait_block(row, now=NOW)
    assert wait["state"] == "expired"
    assert wait["expires_in_seconds"] == 0
    # Expired jobs never carry queue facts.
    assert (wait["position"], wait["queue_size"], wait["eta_seconds"]) == (None, None, None)


def test_a_done_job_is_not_reported_as_queued():
    assert pc_wait_block(_dispatch(state="done"), now=NOW)["state"] == "running"


def test_a_reason_is_only_echoed_when_it_is_one_we_know():
    assert pc_wait_block(_dispatch(wait_reason="pc_offline"), now=NOW)["reason"] == "pc_offline"
    assert pc_wait_block(_dispatch(wait_reason="made_up"), now=NOW)["reason"] is None
