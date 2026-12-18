"""#10112: Chat Worker keeps the existing owner-enrollment decision and rejects
an unauthenticated Android challenge before any private Identity/Broker RPC.
"""
from __future__ import annotations

import asyncio
from dataclasses import replace

import httpx

from app.app_factory import create_app
from app.config import Settings
from app.connector_owner_runtime_mount import compose_owner_enrollment_from_worker
from app.worker_config import (
    IDENTITY_AUTHORITY_SERVICE_BINDING_NAME as IDENTITY_BINDING,
    LOCAL_AGENT_BROKER_AUTHORITY_SERVICE_BINDING_NAME as BROKER_BINDING,
)

ORIGIN = "https://chat.padiem.net"
CHALLENGE_PATH = "/api/claw/connector/android-enrollment/challenge"
REDEEM_PATH = "/api/claw/connector/enrollments/redeem"
DISCONNECT_PATH = "/api/claw/connector/android-enrollment/disconnect"
_OWNER_PRODUCTION_SCOPE = "owner-controlled-production-4139"
_IDENTITY_METHODS = (
    "grant_connector_enrollment_consent",
    "revoke_connector_enrollment_consent",
    "resolve_connector_enrollment_consent_for_device",
    "bind_connector_enrollment_challenge",
    "authorize_connector_enrollment_redeem",
)
_BROKER_METHODS = (
    "issue_enrollment_challenge",
    "get_enrollment_binding",
    "verify_enrollment_bootstrap",
    "redeem_enrollment",
    "revoke_binding",
    "device_directory",
)


class _PrivateIdentity:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def __getattr__(self, method: str):
        if method in _IDENTITY_METHODS:
            async def refused(*args, **kwargs):
                del args, kwargs
                self.calls.append(method)
                raise AssertionError("identity RPC must not run for a signed-out request")

            return refused
        raise AttributeError(method)


class _PrivateBroker:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def __getattr__(self, method: str):
        if method in _BROKER_METHODS:
            async def refused(*args, **kwargs):
                del args, kwargs
                self.calls.append(method)
                raise AssertionError("broker RPC must not run for a signed-out request")

            return refused
        raise AttributeError(method)


class _AuthReadyStore:
    async def get_user(self, user_id):
        del user_id
        return None

    async def list_projects(self, user_id):
        del user_id
        return []


def _production_env(*, phone: bool = False) -> dict:
    env = {
        "PADIEM_CONNECTOR_OWNER_ENROLLMENT_ENABLED": "enabled",
        "PADIEM_CONNECTOR_GATEWAY_RELEASE_SCOPE": _OWNER_PRODUCTION_SCOPE,
        "PADIEM_CONNECTOR_OWNER_PRODUCTION_ENABLED": "enabled",
        IDENTITY_BINDING: _PrivateIdentity(),
        BROKER_BINDING: _PrivateBroker(),
    }
    if phone:
        env["PADIEM_CONNECTOR_PHONE_ENROLLMENT_ENABLED"] = "enabled"
    return env


def _settings() -> Settings:
    return replace(
        Settings.from_values(
            runtime_mode="mock",
            auth_mode="password",
            public_base_url=ORIGIN,
            session_secret="test-only-not-a-real-session-secret",
        ),
        public_base_url=ORIGIN,
    )


def _paths(app) -> set[str]:
    return {getattr(route, "path", "") for route in app.routes}


def test_existing_worker_composition_mounts_challenge_and_phone_routes_by_switch() -> None:
    env = _production_env()
    ports = compose_owner_enrollment_from_worker(env)
    assert ports is not None
    app = create_app(
        settings=_settings(),
        history_store=_AuthReadyStore(),
        connector_owner_enrollment=ports,
    )
    paths = _paths(app)
    assert CHALLENGE_PATH in paths
    assert REDEEM_PATH not in paths
    assert DISCONNECT_PATH not in paths

    phone_ports = compose_owner_enrollment_from_worker(_production_env(phone=True))
    assert phone_ports is not None
    phone_app = create_app(
        settings=_settings(),
        history_store=_AuthReadyStore(),
        connector_owner_enrollment=phone_ports,
    )
    phone_paths = _paths(phone_app)
    assert CHALLENGE_PATH in phone_paths
    assert REDEEM_PATH in phone_paths
    assert DISCONNECT_PATH in phone_paths


def test_worker_rejects_an_unauthenticated_challenge_before_private_rpcs() -> None:
    env = _production_env(phone=True)
    ports = compose_owner_enrollment_from_worker(env)
    assert ports is not None
    app = create_app(
        settings=_settings(),
        history_store=_AuthReadyStore(),
        connector_owner_enrollment=ports,
    )

    async def call() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
        ) as client:
            return await client.post(
                CHALLENGE_PATH,
                json={
                    "device_id": "device.android.10112",
                    "confirmed": True,
                    "confirmation_version": "test-version",
                },
                headers={"Origin": ORIGIN},
            )

    response = asyncio.run(call())
    assert response.status_code == 401
    assert response.json() == {
        "ok": False,
        "error": {"code": "canonical_session_required"},
    }
    assert env[IDENTITY_BINDING].calls == []
    assert env[BROKER_BINDING].calls == []
