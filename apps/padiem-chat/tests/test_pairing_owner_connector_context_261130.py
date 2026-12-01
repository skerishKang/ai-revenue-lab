"""PR-B (Chat host): a paired owner's connector context row is ensured once, in the background."""
import asyncio
import logging
from types import SimpleNamespace

from app import oracle_mesh_presence as presence
from app import pairing_owner_connector_context as ctx
from app.control_plane_identity import IdentityBridgeError


class Authority:
    def __init__(self, error=None):
        self.calls = []
        self.error = error

    async def ensure_connector_context_for_product_user(self, *, product_user_id):
        self.calls.append(product_user_id)
        if self.error is not None:
            raise self.error


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def app_with(authority):
    return SimpleNamespace(state=SimpleNamespace(control_plane_identity_authority=authority))


async def test_the_first_beat_ensures_and_the_window_holds_the_repeats():
    auth = Authority()
    app = app_with(auth)
    clock = Clock()
    assert await ctx.ensure_pairing_owner_context(app, "usr_owner", clock=clock) == "ensured"
    assert await ctx.ensure_pairing_owner_context(app, "usr_owner", clock=clock) == "throttled"
    clock.now += ctx.ENSURED_TTL_SECONDS - 1
    assert await ctx.ensure_pairing_owner_context(app, "usr_owner", clock=clock) == "throttled"
    clock.now += 2
    assert await ctx.ensure_pairing_owner_context(app, "usr_owner", clock=clock) == "ensured"
    assert auth.calls == ["usr_owner", "usr_owner"]


async def test_a_refusal_is_retried_only_after_the_retry_window_and_never_raises():
    auth = Authority(error=IdentityBridgeError(503, "control_plane_identity_unavailable", "unavailable"))
    app = app_with(auth)
    clock = Clock()
    assert await ctx.ensure_pairing_owner_context(app, "usr_owner", clock=clock) == "retry_later"
    clock.now += ctx.RETRY_TTL_SECONDS - 1
    assert await ctx.ensure_pairing_owner_context(app, "usr_owner", clock=clock) == "throttled"
    clock.now += 2
    auth.error = None
    assert await ctx.ensure_pairing_owner_context(app, "usr_owner", clock=clock) == "ensured"
    assert auth.calls == ["usr_owner", "usr_owner"]


async def test_each_owner_keeps_an_independent_window():
    auth = Authority()
    app = app_with(auth)
    clock = Clock()
    assert await ctx.ensure_pairing_owner_context(app, "usr_a", clock=clock) == "ensured"
    assert await ctx.ensure_pairing_owner_context(app, "usr_b", clock=clock) == "ensured"
    assert auth.calls == ["usr_a", "usr_b"]


async def test_no_authority_method_or_no_owner_is_a_quiet_skip():
    clock = Clock()
    bare = SimpleNamespace(state=SimpleNamespace())
    assert await ctx.ensure_pairing_owner_context(bare, "usr_a", clock=clock) == "unavailable"
    assert ctx.schedule_pairing_owner_context(bare, "usr_a", clock=clock) is False
    assert await ctx.ensure_pairing_owner_context(app_with(Authority()), "", clock=clock) == "skipped"


async def test_scheduling_returns_at_once_and_a_failure_stays_in_the_background(caplog):
    caplog.set_level(logging.WARNING)
    auth = Authority(error=RuntimeError("private-detail-fixture"))
    app = app_with(auth)
    clock = Clock()
    assert ctx.schedule_pairing_owner_context(app, "usr_owner", clock=clock) is True
    assert auth.calls == []
    while ctx._BACKGROUND:
        await asyncio.sleep(0)
    assert auth.calls == ["usr_owner"]
    assert "private-detail-fixture" not in caplog.text
    assert ctx.schedule_pairing_owner_context(app, "usr_owner", clock=clock) is False


async def test_a_failed_schedule_never_costs_the_presence_receipt(monkeypatch):
    recorded = []

    def broken(app, owner):
        raise RuntimeError("unexpected-fixture")

    monkeypatch.setattr(presence, "schedule_pairing_owner_context", broken)

    class Store:
        async def upsert(self, **kwargs):
            recorded.append(kwargs["device_id"])

    class Pairing:
        async def device_scope(self, *, device_id):
            return {"device_id": device_id, "account_refs": ["usr_a"]}

    app = SimpleNamespace(state=SimpleNamespace(
        mesh_device_presence_store=Store(), pc_device_pairing_store=Pairing(),
        mesh_presence_generation_resolver=None))
    entries = [{"device_id": "pc-device-fixture", "connected": True, "agent_name": None}]
    await presence._record_mesh_presence(SimpleNamespace(app=app), None, entries)
    assert recorded == ["pc-device-fixture"]


async def test_a_presence_beat_from_an_active_pc_link_schedules_each_of_its_owners(monkeypatch):
    scheduled = []
    monkeypatch.setattr(presence, "schedule_pairing_owner_context",
                        lambda app, owner: scheduled.append(owner) or True)

    class Store:
        async def upsert(self, **_kwargs):
            return None

    class Pairing:
        async def device_scope(self, *, device_id):
            return {"device_id": device_id, "account_refs": ["usr_a", "usr_b"]}

    app = SimpleNamespace(state=SimpleNamespace(
        mesh_device_presence_store=Store(), pc_device_pairing_store=Pairing(),
        mesh_presence_generation_resolver=None))
    request = SimpleNamespace(app=app)
    entries = [{"device_id": "pc-device-fixture", "connected": True, "agent_name": None}]
    await presence._record_mesh_presence(request, None, entries)
    assert scheduled == ["usr_a", "usr_b"]


async def test_a_closed_switch_refusal_waits_six_hours_and_logs_only_its_code(caplog):
    caplog.set_level(logging.WARNING)
    auth = Authority(error=IdentityBridgeError(
        503, "connector_context_ensure_rpc_disabled", "Canonical identity request was rejected."))
    app = app_with(auth)
    clock = Clock()
    assert await ctx.ensure_pairing_owner_context(app, "usr_owner", clock=clock) == "retry_later"
    assert "code=connector_context_ensure_rpc_disabled" in caplog.text
    assert "usr_owner" not in caplog.text
    clock.now += ctx.RETRY_TTL_SECONDS + 1
    assert await ctx.ensure_pairing_owner_context(app, "usr_owner", clock=clock) == "throttled"
    clock.now += ctx.DISABLED_TTL_SECONDS - ctx.RETRY_TTL_SECONDS - 2
    assert await ctx.ensure_pairing_owner_context(app, "usr_owner", clock=clock) == "throttled"
    clock.now += 2
    assert await ctx.ensure_pairing_owner_context(app, "usr_owner", clock=clock) == "retry_later"
    assert auth.calls == ["usr_owner", "usr_owner"]


async def test_other_refusals_keep_the_ten_minute_retry():
    auth = Authority(error=IdentityBridgeError(503, "canonical_product_identity_link_not_found", "unavailable"))
    app = app_with(auth)
    clock = Clock()
    assert await ctx.ensure_pairing_owner_context(app, "usr_owner", clock=clock) == "retry_later"
    clock.now += ctx.RETRY_TTL_SECONDS + 1
    assert await ctx.ensure_pairing_owner_context(app, "usr_owner", clock=clock) == "retry_later"
    assert auth.calls == ["usr_owner", "usr_owner"]


async def test_a_code_that_is_not_a_plain_token_is_logged_as_other(caplog):
    caplog.set_level(logging.WARNING)
    auth = Authority(error=IdentityBridgeError(503, "owner usr_owner device fixture", "unavailable"))
    app = app_with(auth)
    assert await ctx.ensure_pairing_owner_context(app, "usr_owner", clock=Clock()) == "retry_later"
    assert "code=other" in caplog.text
    assert "usr_owner" not in caplog.text
