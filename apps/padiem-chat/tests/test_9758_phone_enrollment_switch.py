"""#9758: the phone enrollment switch is default OFF and changes nothing when off.

With `PADIEM_CONNECTOR_PHONE_ENROLLMENT_ENABLED` absent (or not exactly
"enabled") the composed ports carry no phone port, no phone route is
registered, and the product route table is exactly the previous one. Switched
on, the two phone routes exist and the existing owner routes are unchanged.
"""
from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import httpx
import pytest

from app.app_factory import create_app
from app.config import Settings
from app.connector_owner_runtime_mount import compose_owner_enrollment_from_worker
from app.connector_phone_enrollment import CanonicalPhoneEnrollmentCompletion
from app.worker_config import (
    IDENTITY_AUTHORITY_SERVICE_BINDING_NAME as IDENTITY_BINDING,
    LOCAL_AGENT_BROKER_AUTHORITY_SERVICE_BINDING_NAME as BROKER_BINDING,
)

ORIGIN = "https://chat.padiem.net"
CHALLENGE_PATH = "/api/claw/connector/android-enrollment/challenge"
REDEEM_PATH = "/api/claw/connector/enrollments/redeem"
DISCONNECT_PATH = "/api/claw/connector/android-enrollment/disconnect"
OWNER_PATHS = (
    "/api/claw/connector/enrollments/consent/grant",
    "/api/claw/connector/enrollments/consent/revoke",
    "/api/claw/connector/enrollments/issue",
)
ENABLED = {
    "PADIEM_CONNECTOR_OWNER_ENROLLMENT_ENABLED": "enabled",
    "PADIEM_CONNECTOR_GATEWAY_RELEASE_SCOPE": "isolated-operator-acceptance-4139",
}
PHONE_ENABLED = {**ENABLED, "PADIEM_CONNECTOR_PHONE_ENROLLMENT_ENABLED": "enabled"}

_IDENTITY_METHODS = (
    "grant_connector_enrollment_consent", "revoke_connector_enrollment_consent",
    "resolve_connector_enrollment_consent_for_device",
    "bind_connector_enrollment_challenge", "authorize_connector_enrollment_redeem",
)
_BROKER_METHODS = (
    "issue_enrollment_challenge", "get_enrollment_binding",
    "verify_enrollment_bootstrap", "redeem_enrollment", "revoke_binding",
)


class _PrivateIdentity:
    def __getattr__(self, method: str) -> Any:
        if method in _IDENTITY_METHODS:
            async def no_network(*args: Any, **kwargs: Any) -> Any:
                raise AssertionError("private identity RPC is not needed for this test")

            return no_network
        raise AttributeError(method)


class _PrivateBroker:
    def __init__(self, *, device_directory: bool = True) -> None:
        self._device_directory = device_directory

    def __getattr__(self, method: str) -> Any:
        if method in _BROKER_METHODS or (
            method == "device_directory" and self._device_directory
        ):
            async def no_network(*args: Any, **kwargs: Any) -> Any:
                raise AssertionError("private broker RPC is not needed for this test")

            return no_network
        raise AttributeError(method)


def _env(*, phone: bool = True, device_directory: bool = True) -> dict[str, Any]:
    base: dict[str, Any] = PHONE_ENABLED if phone else ENABLED
    return {
        **base,
        IDENTITY_BINDING: _PrivateIdentity(),
        BROKER_BINDING: _PrivateBroker(device_directory=device_directory),
    }


def _settings() -> Any:
    return replace(Settings.from_env(), public_base_url=ORIGIN)


def _paths(app: Any) -> list[str]:
    return [route.path for route in app.routes]


def test_switch_absent_keeps_the_ports_and_route_table_exactly_as_before() -> None:
    base_env = _env(phone=False)
    for env in (base_env,
                {**base_env, "PADIEM_CONNECTOR_PHONE_ENROLLMENT_ENABLED": "true"},
                {**base_env, "PADIEM_CONNECTOR_PHONE_ENROLLMENT_ENABLED": True},
                {**base_env, "PADIEM_CONNECTOR_PHONE_ENROLLMENT_ENABLED": "off"}):
        ports = compose_owner_enrollment_from_worker(env)
        assert ports is not None
        assert ports.phone is None

    ports = compose_owner_enrollment_from_worker(base_env)
    app = create_app(settings=_settings(), connector_owner_enrollment=ports)
    paths = _paths(app)
    for path in OWNER_PATHS:
        assert path in paths
    assert REDEEM_PATH not in paths
    assert DISCONNECT_PATH not in paths
    assert getattr(app.state, "connector_phone_enrollment", None) is None

    # The default product app has none of these connector routes at all.
    default_app = create_app(settings=_settings())
    assert REDEEM_PATH not in _paths(default_app)
    assert DISCONNECT_PATH not in _paths(default_app)
    assert getattr(default_app.state, "connector_phone_enrollment", None) is None


def test_switch_on_composes_the_phone_port_and_mounts_the_two_routes() -> None:
    ports = compose_owner_enrollment_from_worker(_env(phone=True))
    assert ports is not None
    assert isinstance(ports.phone, CanonicalPhoneEnrollmentCompletion)
    app = create_app(settings=_settings(), connector_owner_enrollment=ports)
    paths = _paths(app)
    for path in OWNER_PATHS:
        assert path in paths
    for path in (REDEEM_PATH, DISCONNECT_PATH):
        assert path in paths
        route = next(route for route in app.routes if route.path == path)
        assert route.methods == {"POST"}
    assert app.state.connector_phone_enrollment is ports.phone
    assert app.routes[-1].name == "static"


def test_switch_on_without_the_broker_device_directory_fails_before_mounting() -> None:
    with pytest.raises(ValueError, match="phone enrollment"):
        compose_owner_enrollment_from_worker(_env(phone=True, device_directory=False))


def test_the_central_origin_guard_blocks_a_foreign_origin_disconnect() -> None:
    """Same-origin guard runs before the route: a cookie + foreign Origin is 403."""
    ports = compose_owner_enrollment_from_worker(_env(phone=True))
    assert ports is not None
    app = create_app(settings=_settings(), connector_owner_enrollment=ports)

    async def call(origin: str) -> Any:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
        ) as client:
            return await client.post(
                DISCONNECT_PATH,
                json={"device_id": "device.android.9758", "confirmed": True},
                headers={
                    "Origin": origin,
                    "Cookie": "padiem_session=not-a-real-session",
                },
            )

    denied = asyncio.run(call("https://evil.example"))
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "origin_rejected"
