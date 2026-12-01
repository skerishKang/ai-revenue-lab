"""PR-B: the connector-context hook is counted, and the real presence path reaches it.

The earlier tests stub the hook itself, so they never proved the real path. These
run the real presence receipt and the real ensure, through the same wrapper the
Chat host installs, and check what each silent exit now leaves behind.
"""

import asyncio
import logging
from types import SimpleNamespace

from app import oracle_mesh_presence as presence
from app import pairing_owner_connector_context as ctx
from app.control_plane_identity import IdentityBridgeError
from app.identity_call_cache import CachedIdentityAuthority
from app.pairing_context_minute import ContextMinute

DEVICE = "pc-device-fixture"
OWNER = "usr_owner_fixture"


class Inner:
    def __init__(self, error=None):
        self.calls = []
        self.error = error

    async def ensure_connector_context_for_product_user(self, *, product_user_id):
        self.calls.append(product_user_id)
        if self.error is not None:
            raise self.error


class Store:
    def __init__(self):
        self.written = []

    async def upsert(self, **kwargs):
        self.written.append(kwargs["device_id"])


class Pairing:
    def __init__(self, scope=None, error=None):
        self.scope = scope
        self.error = error

    async def device_scope(self, *, device_id):
        if self.error is not None:
            raise self.error
        return self.scope


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def linked(owner=OWNER):
    return {"device_id": DEVICE, "account_refs": [owner]}


def app_for(authority=None, pairing=None, minute=None, store=None):
    state = SimpleNamespace(
        mesh_device_presence_store=store or Store(),
        pc_device_pairing_store=pairing,
        mesh_presence_generation_resolver=None,
        control_plane_identity_authority=authority,
    )
    if minute is not None:
        state.pairing_connector_context_minute = minute
    return SimpleNamespace(state=state)


def map_only(scope=None):
    """The deployment ownership map: answers only when the directory did not."""
    return SimpleNamespace(device_scope=lambda *, device_id: scope)


async def beat(app, source=None):
    entries = [{"device_id": DEVICE, "connected": True, "agent_name": None}]
    return await presence._record_mesh_presence(
        SimpleNamespace(app=app), source or map_only(), entries)


async def drain():
    while ctx._BACKGROUND:
        await asyncio.sleep(0)


async def test_the_wrapped_authority_is_reached_through_the_real_presence_path():
    inner = Inner()
    minute = ContextMinute(Clock())
    app = app_for(authority=CachedIdentityAuthority(inner),
                  pairing=Pairing(scope=linked()), minute=minute)
    await beat(app)
    await drain()
    assert inner.calls == [OWNER]
    counts = minute.snapshot()
    assert counts["scheduled"] == 1
    assert counts["ensured"] == 1


async def test_a_directory_miss_never_ensures_and_is_counted_as_no_link():
    inner = Inner()
    minute = ContextMinute(Clock())
    app = app_for(authority=CachedIdentityAuthority(inner),
                  pairing=Pairing(scope=None), minute=minute)
    await beat(app, map_only(scope={"device_id": DEVICE, "account_ref": OWNER}))
    await drain()
    assert inner.calls == []
    assert minute.snapshot()["no_link"] == 1


async def test_a_failed_directory_call_is_counted_and_the_receipt_is_still_written():
    inner = Inner()
    store = Store()
    minute = ContextMinute(Clock())
    app = app_for(authority=CachedIdentityAuthority(inner),
                  pairing=Pairing(error=RuntimeError("queue-fixture")),
                  minute=minute, store=store)
    await beat(app, map_only(scope={"device_id": DEVICE, "account_ref": OWNER}))
    await drain()
    assert inner.calls == []
    assert store.written == [DEVICE]
    assert minute.snapshot()["directory_error"] == 1


async def test_no_authority_is_counted_as_unavailable_and_nothing_is_scheduled():
    minute = ContextMinute(Clock())
    app = app_for(authority=None, pairing=Pairing(scope=linked()), minute=minute)
    await beat(app)
    await drain()
    counts = minute.snapshot()
    assert counts["unavailable"] == 1
    assert counts["scheduled"] == 0


async def test_a_second_beat_inside_the_window_is_counted_as_throttled():
    inner = Inner()
    minute = ContextMinute(Clock())
    app = app_for(authority=CachedIdentityAuthority(inner),
                  pairing=Pairing(scope=linked()), minute=minute)
    await beat(app)
    await drain()
    await beat(app)
    await drain()
    assert inner.calls == [OWNER]
    assert minute.snapshot()["throttled"] == 1


async def test_a_refusal_is_counted_as_retry_later_without_naming_the_owner(caplog):
    caplog.set_level(logging.WARNING)
    inner = Inner(error=IdentityBridgeError(503, "control_plane_identity_unavailable", "unavailable"))
    minute = ContextMinute(Clock())
    app = app_for(authority=CachedIdentityAuthority(inner),
                  pairing=Pairing(scope=linked()), minute=minute)
    await beat(app)
    await drain()
    assert minute.snapshot()["retry_later"] == 1
    assert OWNER not in caplog.text


async def test_the_minute_line_is_one_warning_with_counts_and_no_identifiers(caplog):
    caplog.set_level(logging.WARNING)
    clock = Clock()
    minute = ContextMinute(clock)
    app = app_for(authority=None, pairing=Pairing(scope=linked()), minute=minute)
    await beat(app)
    clock.now += 61
    await beat(app)
    lines = [r.getMessage() for r in caplog.records if "pairing_connector_context_minute" in r.getMessage()]
    assert len(lines) == 1
    assert [r.levelno for r in caplog.records if "pairing_connector_context_minute" in r.getMessage()] == [logging.WARNING]
    assert "unavailable=1" in lines[0]
    assert "scheduled=0" in lines[0] and "throttled=0" in lines[0]
    assert OWNER not in caplog.text and DEVICE not in caplog.text


def test_a_minute_with_no_outcomes_writes_no_line(caplog):
    caplog.set_level(logging.WARNING)
    ContextMinute(Clock()).flush()
    assert "pairing_connector_context_minute" not in caplog.text
