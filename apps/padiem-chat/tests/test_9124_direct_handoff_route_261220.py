"""#9124 A2: only a signed-in global administrator starts one link's Mesh-bound direct handoff."""
from __future__ import annotations

from unittest import mock

import httpx
import pytest
from starlette.applications import Starlette
from starlette.routing import Route

from app import pc_device_pairing_routes as routes

URL = routes.PC_DIRECT_HANDOFF_PATH.replace("{link_id}", "pclink_" + "a" * 32)


class _Admin:
    def __init__(self, allowed):
        self.allowed = allowed

    async def is_global_model_admin(self, *, user_id):
        return self.allowed and user_id == "usr_" + "a" * 32


class _Store:
    def __init__(self, answer):
        self.answer = answer
        self.asked = []

    async def start_direct_handoff(self, *, user_id, link_id, now):
        self.asked.append((user_id, link_id))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def _chat(store, *, session="usr_" + "a" * 32, admin=True):
    chat = Starlette(routes=[
        Route(routes.PC_DIRECT_HANDOFF_PATH, routes.pc_direct_handoff_start, methods=["POST"]),
    ])
    chat.state.pc_device_pairing_store = store
    return chat, session, admin


async def _post(store, *, session="usr_" + "a" * 32, admin=True):
    chat, _, _ = _chat(store, session=session, admin=admin)

    class _Authority:
        async def is_global_model_admin(self, *, user_id):
            return _Admin(admin).allowed and user_id == session

    transport = httpx.ASGITransport(app=chat)
    async with httpx.AsyncClient(transport=transport, base_url="https://chat.invalid") as client:
        with mock.patch.object(routes, "current_user_id", return_value=session), \
                mock.patch("app.platform_admin_authority.platform_authority_for",
                           return_value=_Authority()):
            return await client.post(URL, json={})


def _run(coro):
    import asyncio

    return asyncio.run(asyncio.wait_for(coro, timeout=30))


def test_no_session_is_refused_before_the_store_is_touched():
    store = _Store({"handoff_id": "x"})
    response = _run(_post(store, session=None, admin=True))
    assert response.status_code == 401
    assert not store.asked


def test_a_member_who_is_not_administrator_is_refused():
    store = _Store({"handoff_id": "x"})
    response = _run(_post(store, admin=False))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "pc_pairing_managed_not_admin"
    assert not store.asked


def test_switch_off_or_ineligible_link_answers_404():
    store = _Store(None)
    response = _run(_post(store, admin=True))
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "pc_direct_handoff_unavailable"
    assert len(store.asked) == 1


def test_a_started_handoff_answers_the_ids_and_expiry():
    store = _Store({"handoff_id": "pcdh_1", "first_dispatch_id": "dsp_1",
                    "expires_at": "2026-12-20T02:10:00.000Z"})
    response = _run(_post(store, admin=True))
    assert response.status_code == 200
    assert response.json() == {"ok": True, "handoff_id": "pcdh_1",
                               "first_dispatch_id": "dsp_1",
                               "expires_at": "2026-12-20T02:10:00.000Z"}


def test_a_store_failure_is_not_reported_as_started():
    store = _Store(RuntimeError("queue down"))
    response = _run(_post(store, admin=True))
    assert response.status_code >= 500
    assert response.json()["ok"] is False


def test_a_missing_store_is_unavailable():
    response = _run(_post(None, admin=True))
    assert response.status_code == 503
