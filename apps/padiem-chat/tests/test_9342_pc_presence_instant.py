"""#9342: a stale PC receipt is confirmed once, now, instead of refusing the call.

The online judgment accepts a receipt for 180 s and, since the periodic server-to-PC check was
turned off, the executor's presence beat does not renew every connected PC. A member PC stayed
running while every call to it was refused ``device_offline``. These tests pin the one-shot
confirmation: a fresh receipt is never asked about, a stale one is asked once and stamped when the
PC answers, and a PC that does not answer inside the budget is refused exactly as before.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app import pc_presence_instant as instant
from app.chat_pc_drive import pc_execution_readiness
from app.claw_local_access_source import mesh_presence_connected

# The fixture used to pin a fixed instant (2026-12-06 midnight); once the real
# clock passed it by more than the 180 s window, every read judged its receipts
# stale and the asks assertions broke - a date-dependent failure, not a rule
# change. Anchor NOW to the running clock so the ages below stay what they mean.
NOW = datetime.now(timezone.utc)
DEVICE = "node//memberpc@Dd2cdFixture"
OTHER = "node//otherpc@Dd2cdFixture"


def receipt(*, device_id: str = DEVICE, seconds_ago: float = 0.0,
            connected: bool = True, source: str = "mesh",
            generation: int | None = None) -> dict:
    return {
        "device_id": device_id,
        "connected": connected,
        "received_at": (NOW - timedelta(seconds=seconds_ago)).isoformat(),
        "credential_generation": generation,
        "source": source,
        "account_refs": None,
    }


class PresenceStore:
    def __init__(self, rows: dict):
        self.rows = dict(rows)
        self.writes: list[dict] = []

    async def load(self, device_id: str):
        return self.rows.get(device_id)

    async def upsert(self, *, device_id, connected, received_at, credential_generation,
                     source, account_refs=None):
        self.writes.append({
            "device_id": device_id, "connected": connected, "received_at": received_at,
            "credential_generation": credential_generation, "source": source,
        })
        self.rows[device_id] = {
            **receipt(device_id=device_id, connected=connected, source=source,
                      generation=credential_generation),
            "received_at": received_at.isoformat(),
        }
        return True


class DriveStore:
    """The queue ask: ``answers`` decides whether a new helper report arrives."""

    def __init__(self, *, verdict: str = "asked", answers: bool = True):
        self.verdict = verdict
        self.answers = answers
        self.asks = 0
        self.stored = {"received_at": (NOW - timedelta(seconds=600)).isoformat()}

    async def request_helper_refresh(self, *, device_id, **_extra):
        self.asks += 1
        if self.answers:
            self.stored = {"received_at": NOW.isoformat()}
        return self.verdict

    async def load_helper_ready(self, *, device_id, include_versions=False):
        return self.stored


class Clock:
    def __init__(self) -> None:
        self.seconds = 100.0

    def monotonic(self) -> float:
        return self.seconds

    async def sleep(self, seconds: float) -> None:
        self.seconds += seconds


def state(*, presence: PresenceStore, drive: DriveStore | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        mesh_device_presence_store=presence,
        mesh_device_drive_store=drive if drive is not None else DriveStore(),
    )


async def online(app_state, device_id: str = DEVICE, *, clock: Clock | None = None,
                 budget: float = instant.CONFIRM_BUDGET_SECONDS) -> bool:
    clock = clock or Clock()
    return await instant.pc_online_now(
        app_state, device_id, now=NOW, budget_seconds=budget,
        sleep=clock.sleep, monotonic=clock.monotonic,
    )


def test_fresh_receipt_is_not_asked_about():
    drive = DriveStore()
    app_state = state(presence=PresenceStore({DEVICE: receipt(seconds_ago=10)}), drive=drive)
    assert asyncio.run(online(app_state)) is True
    assert drive.asks == 0


def test_a_receipt_written_while_the_read_was_in_flight_is_fresh():
    """#261202: a row stamped after the caller's moment is not in the future."""
    stamped = datetime.now(timezone.utc)
    presence = PresenceStore({DEVICE: {**receipt(), "received_at": stamped.isoformat()}})
    drive = DriveStore()
    clock = Clock()
    asked_at = stamped - timedelta(milliseconds=5)
    assert asyncio.run(instant.pc_online_now(
        state(presence=presence, drive=drive), DEVICE, now=asked_at,
        sleep=clock.sleep, monotonic=clock.monotonic,
    )) is True
    assert drive.asks == 0


def test_stale_receipt_is_confirmed_once_and_stamped():
    presence = PresenceStore({DEVICE: receipt(seconds_ago=600)})
    drive = DriveStore()
    assert asyncio.run(online(state(presence=presence, drive=drive))) is True
    assert drive.asks == 1
    assert [write["connected"] for write in presence.writes] == [True]
    # The display rule (#9222) reads the same stamped receipt: access and display agree.
    # The stamp lands on the judged moment - the later of the read and the call (#261202
    # keeps the row out of the past) - which can sit past NOW by however long the import
    # and the test are apart, so judge exactly at the stamp, as a reader right then does.
    stamped = presence.rows[DEVICE]["received_at"]
    assert mesh_presence_connected(presence.rows[DEVICE], device_id=DEVICE,
                                  now=datetime.fromisoformat(stamped)) is True


def test_stale_receipt_without_an_answer_is_refused():
    presence = PresenceStore({DEVICE: receipt(seconds_ago=600)})
    drive = DriveStore(answers=False)
    assert asyncio.run(online(state(presence=presence, drive=drive))) is False
    assert presence.writes == []


def test_queue_backoff_is_refused_without_a_second_ask():
    presence = PresenceStore({DEVICE: receipt(seconds_ago=600)})
    drive = DriveStore(verdict="backoff", answers=False)
    assert asyncio.run(online(state(presence=presence, drive=drive))) is False
    assert drive.asks == 1
    assert presence.writes == []


def test_the_wait_is_bounded_by_the_budget():
    presence = PresenceStore({DEVICE: receipt(seconds_ago=600)})
    drive = DriveStore(answers=False)
    clock = Clock()
    started = clock.monotonic()
    assert asyncio.run(online(state(presence=presence, drive=drive), clock=clock)) is False
    assert clock.monotonic() - started == pytest.approx(instant.CONFIRM_BUDGET_SECONDS)
    assert presence.writes == []


def test_a_pc_that_answers_nothing_inside_the_budget_is_refused():
    presence = PresenceStore({DEVICE: receipt(seconds_ago=600)})
    drive = DriveStore(answers=False)
    assert asyncio.run(online(state(presence=presence, drive=drive),
                              budget=0.5)) is False
    assert presence.writes == []


def test_two_calls_for_one_pc_share_one_ask():
    presence = PresenceStore({DEVICE: receipt(seconds_ago=600)})
    drive = DriveStore()

    async def both():
        app_state = state(presence=presence, drive=drive)
        clock = Clock()
        return await asyncio.gather(
            online(app_state, clock=clock), online(app_state, clock=clock),
        )

    assert asyncio.run(both()) == [True, True]
    assert drive.asks == 1


def test_an_answer_is_reused_for_the_cache_window():
    presence = PresenceStore({DEVICE: receipt(seconds_ago=600)})
    drive = DriveStore()
    app_state = state(presence=presence, drive=drive)
    clock = Clock()

    async def twice():
        first = await online(app_state, clock=clock)
        second = await online(app_state, clock=clock)
        return first, second

    assert asyncio.run(twice()) == (True, True)
    assert drive.asks == 1


def test_a_receipt_that_was_never_written_keeps_todays_behaviour():
    presence = PresenceStore({})
    drive = DriveStore(answers=False)
    # Unknown presence never refused a call before this module existed, and it still does not.
    assert asyncio.run(online(state(presence=presence, drive=drive))) is True
    assert presence.writes == []


def test_a_missing_receipt_is_written_when_the_pc_answers():
    presence = PresenceStore({})
    drive = DriveStore()
    assert asyncio.run(online(state(presence=presence, drive=drive))) is True
    assert drive.asks == 1
    stamped = presence.rows[DEVICE]["received_at"]
    assert mesh_presence_connected(presence.rows[DEVICE], device_id=DEVICE,
                                  now=datetime.fromisoformat(stamped)) is True


def test_a_broker_receipt_keeps_its_source_and_generation():
    presence = PresenceStore({DEVICE: receipt(seconds_ago=600, source="broker", generation=7)})
    drive = DriveStore()
    assert asyncio.run(online(state(presence=presence, drive=drive))) is True
    write = presence.writes[0]
    assert (write["source"], write["credential_generation"]) == ("broker", 7)


def test_the_pc_that_was_asked_is_the_one_the_caller_named():
    presence = PresenceStore({DEVICE: receipt(seconds_ago=600), OTHER: receipt(device_id=OTHER)})
    drive = DriveStore()
    assert asyncio.run(online(state(presence=presence, drive=drive), OTHER)) is True
    assert list(presence.rows) == [DEVICE, OTHER]
    assert presence.rows[DEVICE]["received_at"] == receipt(seconds_ago=600)["received_at"]


class _Request:
    def __init__(self, app_state):
        self.app = SimpleNamespace(state=app_state)


class _Context:
    def __init__(self, device_id: str):
        self.selection_offline = False
        self.selected_confirmed = True
        self.tool_available = True
        self.execution_device_id = device_id


def _drive_ready_state(*, answers: bool, seconds_ago: float = 600.0) -> SimpleNamespace:
    return state(presence=PresenceStore({DEVICE: receipt(seconds_ago=seconds_ago)}),
                 drive=DriveStore(answers=answers))


def test_readiness_refuses_when_the_pc_does_not_answer():
    app_state = _drive_ready_state(answers=False)
    ready, reason = asyncio.run(pc_execution_readiness(
        _Request(app_state), None, owner_ref="usr_member", device_id=DEVICE,
        context=_Context(DEVICE), grant_check=_never_called,
    ))
    assert (ready, reason) == (False, "device_offline")


def test_readiness_proceeds_when_the_pc_answered():
    app_state = _drive_ready_state(answers=True, seconds_ago=10)
    granted: list[str] = []

    async def grant(_request, _session, *, device_id, owner_ref, denied_reason):
        granted.append(device_id)
        return True

    ready, reason = asyncio.run(pc_execution_readiness(
        _Request(app_state), None, owner_ref="usr_member", device_id=DEVICE,
        context=_Context(DEVICE), grant_check=grant,
    ))
    assert (ready, reason) == (True, "ready")
    assert granted == [DEVICE]


def test_the_grant_still_decides_after_a_confirmed_pc():
    app_state = _drive_ready_state(answers=True)

    async def denied(_request, _session, *, device_id, owner_ref, denied_reason):
        denied_reason.append("mesh_grant_denied")
        return False

    ready, reason = asyncio.run(pc_execution_readiness(
        _Request(app_state), None, owner_ref="usr_member", device_id=DEVICE,
        context=_Context(DEVICE), grant_check=denied,
    ))
    assert (ready, reason) == (False, "mesh_grant_denied")


async def _never_called(*_args, **_kwargs):  # pragma: no cover - a denied PC must not reach it
    raise AssertionError("the grant check must not run for a PC that did not answer")
