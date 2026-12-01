import asyncio

import httpx

from app.b14_model_ops_source import HttpsModelOpsSource, REGISTRY_PATH
from app.b14_slot_status_source import HttpsSlotStatusSource
from app.model_admin_source_limits import use_source_limits
from padiem_ai_core.tier_limits import ADMIN_LIMITS, MEMBER_LIMITS


async def test_verified_calls_override_client_deadline_only_in_their_own_task():
    deadlines = []
    def observe(request):
        deadlines.append(request.extensions["timeout"]["read"])
        return httpx.Response(200, json={"ok": True})

    async with asyncio.timeout(3), httpx.AsyncClient(
        transport=httpx.MockTransport(observe), timeout=1.75,
    ) as client:
        slots = HttpsSlotStatusSource("https://example.invalid", "x" * 32, client=client)
        ops = HttpsModelOpsSource("https://example.invalid", "x" * 32, client=client)
        with use_source_limits(ADMIN_LIMITS):
            await slots.fetch()
            await ops.call(REGISTRY_PATH)
            with use_source_limits(MEMBER_LIMITS):
                await slots.fetch()
            await ops.call(REGISTRY_PATH)
        await slots.fetch()
    assert deadlines == [None, None, 1.75, None, 1.75]
