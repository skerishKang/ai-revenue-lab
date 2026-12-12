"""#9124 item 7 — quiet work vs a silent relay, told apart on pc_shell_read.

A long PC command can stay output-silent while the PC is plainly alive: the
executor renews its claim lease, and the PC keeps beating its presence. When
the relay stops, the lease stops moving and the presence beat goes stale.
Before this, both read as the same "PC 작업이 실행 중입니다" with zero bytes.

The read now names the distinction with a closed state code and the last
liveness instant:

* ``running_quiet`` — the lease is alive (claimed_until ahead) and the PC is
  online; the command is working without output. It has one easy sentence.
* ``relay_stale`` — the claim was taken (nonce present) but the lease has run
  out: the executor has stopped renewing, so the relay is silent. The PC may
  still be online. The job is not failed; the lease expiry re-delivers reads
  and the next read after the relay returns continues from the same offset.
* ``pc_offline`` — the PC's presence beat is stale or absent while its claim
  lease is still alive: the executor is renewing from somewhere, but the PC
  itself has not been seen within the presence window. The claim wins: a PC
  whose lease is alive is never reported offline, because a missed presence
  write must not contradict a live lease.

All windows are existing ones, reused as-is: the claim lease is
``ORACLE_MESH_CLAIM_LEASE_SECONDS`` (60) and the presence window is
``MESH_PRESENCE_MAX_AGE_SECONDS`` (180). No new bound is created.

Fake stores and a fixed clock only; every row is built by hand and every
presence row goes through the console's own ``load``. Calls are time-bounded
and no test imports another test.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app import mcp_gateway_shell as shell
from app.history_constants import ORACLE_MESH_CLAIM_LEASE_SECONDS
from app.claw_local_access_source import MESH_PRESENCE_MAX_AGE_SECONDS

USER = "usr_" + "c" * 32
DEVICE = "dev_" + "e" * 24
RUN = "run-quiet7"
JOB = "dsp_" + "0" * 31 + "7"
NOW = datetime(2026, 11, 30, 3, 0, 0, tzinfo=timezone.utc)


def _at(moment):
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _run(coroutine):
    return asyncio.run(asyncio.wait_for(coroutine, 10))


class _Store:
    """One dispatch row plus an optional presence row, both hand-built."""

    def __init__(self, row, *, presence=None, fail=False):
        self.row, self.presence, self.fail = row, presence, fail

    async def get_oracle_mesh_dispatch_for_owner(self, *, user_id, dispatch_id):
        if self.fail:
            raise RuntimeError("queue door silent")
        return dict(self.row) if (user_id == USER and dispatch_id == JOB) else None

    async def get_pc_output_dispatch_for_owner(self, *, user_id, dispatch_id):
        return await self.get_oracle_mesh_dispatch_for_owner(
            user_id=user_id, dispatch_id=dispatch_id)


class _Presence:
    def __init__(self, row):
        self.row = row

    async def load(self, device_id):
        return None if self.row is None else {**self.row, "device_id": device_id}


def _row(*, claimed_until, state="pending", claimed=True):
    return {
        "dispatch_id": JOB, "user_id": USER, "device_id": DEVICE, "run_id": RUN,
        "kind": "command", "state": state, "claimed": claimed,
        "claimed_until": _at(claimed_until) if claimed_until is not None else None,
        "termination": None, "exit_code": None,
        "created_at": _at(NOW - timedelta(seconds=120)),
    }


def _beat(*, seconds_ago, connected=True):
    return {
        "connected": connected, "received_at": _at(NOW - timedelta(seconds=seconds_ago)),
        "last_connected_at": _at(NOW - timedelta(seconds=seconds_ago)),
        "source": "mesh", "credential_generation": None, "account_refs": None,
    }


def _request(store, presence=None):
    state = SimpleNamespace(history_store=store, mcp_gateway_store=_Receipts())
    if presence is not None:
        state.mesh_device_presence_store = _Presence(presence)
    return SimpleNamespace(app=SimpleNamespace(state=state))


class _Receipts:
    async def owns_job_receipt(self, *, identity, job_id):
        return job_id == JOB


def _read(request):
    return _run(shell.execute_pc_shell_read(
        request,
        identity={"user_id": USER, "device_id": DEVICE, "token_id": "mcp_" + "1" * 32},
        subject_id="sub_read",
        arguments={"job_id": JOB},
    ))


def _patch_clock(monkeypatch, now):
    monkeypatch.setattr(shell, "_NOW", lambda: 0.0)
    monkeypatch.setattr(shell, "PC_SHELL_READ_LONG_POLL_SECONDS", 0.0)
    from app import pc_job_liveness as live_mod
    real = live_mod.liveness_fields

    async def fixed(request, *, dispatch, device_id):
        return await real(request, dispatch=dispatch, device_id=device_id, now=now)

    monkeypatch.setattr(shell, "liveness_fields", fixed)


def _witnesses(*, lease_alive=True, presence_fresh=True, presence_seen=True):
    lease_until = NOW + timedelta(seconds=ORACLE_MESH_CLAIM_LEASE_SECONDS // 2)
    if not lease_alive:
        lease_until = NOW - timedelta(seconds=1)
    presence = None
    if presence_seen:
        presence = _beat(seconds_ago=5 if presence_fresh else MESH_PRESENCE_MAX_AGE_SECONDS + 30)
    return _row(claimed_until=lease_until), presence


def test_a_quiet_running_job_reports_running_quiet_with_its_last_beat(monkeypatch):
    _patch_clock(monkeypatch, NOW)
    row, presence = _witnesses()
    assert presence is not None
    result = _read(_request(_Store(row), presence))
    assert result["status"] == "running"
    assert result["code"] == "running_quiet"
    assert result["last_liveness_at"] == presence["received_at"]
    assert "아직 일하는 중" in result["answer"]


def test_a_dead_lease_reports_relay_stale_not_a_failed_job(monkeypatch):
    _patch_clock(monkeypatch, NOW)
    row, presence = _witnesses(lease_alive=False)
    result = _read(_request(_Store(row), presence))
    assert result["status"] == "running"
    assert result["code"] == "relay_stale"
    assert result["retryable"] is True
    assert result["last_liveness_at"] == row["claimed_until"]
    assert "잠시 끊겼" in result["answer"] and "이어서" in result["answer"]


def test_a_live_lease_with_a_stale_beat_is_offline_not_quiet(monkeypatch):
    _patch_clock(monkeypatch, NOW)
    row, presence = _witnesses(presence_fresh=False)
    result = _read(_request(_Store(row), presence))
    assert result["code"] == "pc_offline"
    assert result["last_liveness_at"] == row["claimed_until"]
    assert "연결이 잠시 끊겼" in result["answer"]


def test_a_live_lease_with_no_beat_at_all_is_offline(monkeypatch):
    _patch_clock(monkeypatch, NOW)
    row, _presence = _witnesses(presence_seen=False)
    result = _read(_request(_Store(row), None))
    assert result["code"] == "pc_offline"


def test_a_dead_lease_with_no_beat_is_relay_stale(monkeypatch):
    _patch_clock(monkeypatch, NOW)
    row, _presence = _witnesses(lease_alive=False, presence_seen=False)
    result = _read(_request(_Store(row), None))
    assert result["code"] == "relay_stale"
    assert result["last_liveness_at"] == row["claimed_until"]


def test_a_disconnected_beat_is_offline_even_inside_the_window(monkeypatch):
    _patch_clock(monkeypatch, NOW)
    row, _presence = _witnesses()
    result = _read(_request(_Store(row), _beat(seconds_ago=5, connected=False)))
    assert result["code"] == "pc_offline"
    assert result["last_liveness_at"] == row["claimed_until"]


def test_a_malformed_beat_never_reads_as_quiet(monkeypatch):
    _patch_clock(monkeypatch, NOW)
    row, _presence = _witnesses()
    bad = {"connected": True, "received_at": "not-a-time", "source": "mesh",
           "credential_generation": None, "last_connected_at": None, "account_refs": None}
    result = _read(_request(_Store(row), bad))
    assert result["code"] == "pc_offline"


def test_an_unclaimed_job_is_not_given_a_liveness_verdict(monkeypatch):
    _patch_clock(monkeypatch, NOW)
    result = _read(_request(_Store(_row(claimed_until=None, claimed=False))))
    assert result["status"] == "queued"
    assert result.get("code") != "running_quiet"
    assert "last_liveness_at" not in result


def test_the_same_read_after_the_relay_returns_continues_quiet(monkeypatch):
    _patch_clock(monkeypatch, NOW)
    dead, _presence = _witnesses(lease_alive=False)
    first = _read(_request(_Store(dead)))
    assert first["code"] == "relay_stale"
    live, presence = _witnesses()
    second = _read(_request(_Store(live), presence))
    assert second["code"] == "running_quiet"
    assert second["next_offset"] == 0 and second["output"] == ""


def test_a_finished_read_keeps_its_shape_without_liveness(monkeypatch):
    _patch_clock(monkeypatch, NOW)
    row = _row(claimed_until=None, state="done")
    row.update(termination="exited", exit_code=0)
    result = _read(_request(_Store(row)))
    # The finished read goes through its stored copy; with no run record it
    # answers the terminal-without-output shape, still with no liveness field.
    assert result["status"] in {"completed", "unavailable"}
    assert "last_liveness_at" not in result
    assert result.get("code") != "running_quiet"


def test_a_store_outage_is_still_not_a_failure_of_the_job(monkeypatch):
    _patch_clock(monkeypatch, NOW)
    result = _read(_request(_Store(_row(claimed_until=NOW), fail=True)))
    assert result["status"] == "unavailable"
    assert result["code"] == "pc_job_status_unavailable"
    assert result["retryable"] is True
