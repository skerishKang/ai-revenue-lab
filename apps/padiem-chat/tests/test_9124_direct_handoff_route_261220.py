"""#9124 A2: only a signed-in global administrator starts one link's Mesh-bound direct handoff.

The route body runs under the shared administrator guard, so the view-only role is refused
before the pairing store is ever asked.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest import mock

import httpx
import pytest
from starlette.applications import Starlette
from starlette.routing import Route

from app import central_model_control_routes as central
from app import pc_device_pairing_routes as routes

URL = routes.PC_DIRECT_HANDOFF_PATH.replace("{link_id}", "pclink_" + "a" * 32)
SUPER = "usr_" + "a" * 32
VIEW = "usr_" + "b" * 32
MEMBER = "usr_" + "c" * 32


class _Store:
    def __init__(self, answer):
        self.answer = answer
        self.asked = []

    async def start_direct_handoff(self, *, user_id, link_id, now):
        self.asked.append((user_id, link_id))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class _Authority:
    def __init__(self, role):
        self.role = role

    async def stored_role_for(self, user_id):
        return self.role if user_id == VIEW else None


def _post(store, *, user=SUPER, role=None):
    chat = Starlette(routes=[
        Route(routes.PC_DIRECT_HANDOFF_PATH, routes.pc_direct_handoff_start, methods=["POST"]),
    ])
    chat.state.settings = SimpleNamespace(auth_mode="google")
    chat.state.history_store = object()
    chat.state.pc_device_pairing_store = store
    chat.state.central_model_admin_authorizer = SimpleNamespace(
        is_global_model_admin=lambda *, user_id: user_id == SUPER)

    async def run():
        transport = httpx.ASGITransport(app=chat)
        async with httpx.AsyncClient(transport=transport, base_url="https://chat.invalid") as client:
            with mock.patch.object(routes, "current_user_id", return_value=user),                     mock.patch.object(central, "current_user_id", return_value=user),                     mock.patch("app.central_model_control_routes.platform_authority_for",
                               return_value=_Authority(role)):
                return await client.post(URL, json={})

    return asyncio.run(asyncio.wait_for(run(), timeout=30))


def test_no_session_is_refused_before_the_store_is_touched():
    store = _Store({"handoff_id": "x"})
    response = _post(store, user=None)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "authentication_required"
    assert not store.asked


def test_a_member_without_a_role_is_refused():
    store = _Store({"handoff_id": "x"})
    response = _post(store, user=MEMBER)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "global_model_admin_forbidden"
    assert not store.asked


def test_the_view_only_administrator_is_refused_before_the_store_or_switch_is_asked():
    store = _Store({"handoff_id": "x"})
    response = _post(store, user=VIEW, role="VIEW_ONLY")
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "view_only_admin_forbidden"
    assert not store.asked


def test_switch_off_or_ineligible_link_answers_404():
    store = _Store(None)
    response = _post(store)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "pc_direct_handoff_unavailable"
    assert len(store.asked) == 1


def test_a_started_handoff_answers_the_ids_and_expiry():
    store = _Store({"handoff_id": "pcdh_1", "first_dispatch_id": "dsp_1",
                    "expires_at": "2026-12-20T02:10:00.000Z"})
    response = _post(store)
    assert response.status_code == 200
    assert response.json() == {"ok": True, "handoff_id": "pcdh_1",
                               "first_dispatch_id": "dsp_1",
                               "expires_at": "2026-12-20T02:10:00.000Z"}


def test_a_store_failure_is_not_reported_as_started():
    store = _Store(RuntimeError("queue down"))
    response = _post(store)
    assert response.status_code >= 500
    assert response.json()["ok"] is False


def test_a_missing_store_is_unavailable():
    response = _post(None)
    assert response.status_code == 503
