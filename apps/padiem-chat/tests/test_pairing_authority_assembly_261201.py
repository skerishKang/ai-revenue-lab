"""PR-B: the production assembly, not a recording stand-in.

The hook reads the authority from app.state under one name and calls one method on
it. These tests build the app with the real local startup code (build_app) and the
real Cloudflare identity authority behind the same wrapper, and check that the
owner reaches that method. Without the identity pair the hook is unavailable, and
the reason is logged once.
"""

import asyncio
import logging
import os
from types import SimpleNamespace

import app.local_cpython as local_cpython
from app import pairing_owner_connector_context as ctx
from app.control_plane_identity_worker import CloudflareControlPlaneIdentityAuthority
from app.identity_call_cache import CachedIdentityAuthority

OWNER = "usr_owner_fixture"
BASE_ENV = {
    "PADIEM_CHAT_RUNTIME_MODE": "mock",
    "PADIEM_CHAT_AUTH_MODE": "off",
    "PADIEM_CHAT_WEB_PROVIDER": "off",
    "PADIEM_CHAT_PUBLIC_BASE_URL": "http://127.0.0.1:8773",
    "PADIEM_CHAT_SESSION_SECRET": "test-local-secret-0123456789abcdef",
}
IDENTITY_PAIR = {
    "PADIEM_CHAT_LOCAL_IDENTITY_RPC_ORIGIN": "https://identity.example",
    "PADIEM_CHAT_LOCAL_IDENTITY_RPC_SECRET": "local-service-secret-0123456789abcd",
}


def _start_with(monkeypatch, tmp_path, pair):
    for name in tuple(os.environ):
        if name.startswith(("PADIEM_", "PC_QUEUE_")):
            monkeypatch.delenv(name)
    values = dict(BASE_ENV, PADIEM_LOCAL_DEV="1", PADIEM_CHAT_LOCAL_DATA_DIR=str(tmp_path), **pair)
    for name, value in values.items():
        monkeypatch.setenv(name, value)


async def _drain():
    while ctx._BACKGROUND:
        await asyncio.sleep(0)


def test_the_real_startup_with_the_identity_pair_reaches_the_ensure_method(monkeypatch, tmp_path):
    _start_with(monkeypatch, tmp_path, IDENTITY_PAIR)
    app = local_cpython.build_app()
    authority = app.state.control_plane_identity_authority
    assert isinstance(authority, CachedIdentityAuthority)
    assert isinstance(authority._inner, CloudflareControlPlaneIdentityAuthority)
    assert callable(ctx._authority_ensure(app))

    calls = []

    async def record(*, product_user_id):
        calls.append(product_user_id)

    # Only the network call is replaced; the lookup path is the production one.
    authority._inner.ensure_connector_context_for_product_user = record

    async def beat():
        assert ctx.schedule_pairing_owner_context(app, OWNER) is True
        await _drain()

    asyncio.run(beat())
    assert calls == [OWNER]


def test_the_real_startup_without_the_pair_is_unavailable_and_says_why_once(monkeypatch, tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    _start_with(monkeypatch, tmp_path, {})
    app = local_cpython.build_app()
    assert app.state.control_plane_identity_authority is None
    assert ctx._authority_ensure(app) is None
    for _ in range(3):
        assert ctx.schedule_pairing_owner_context(app, OWNER) is False
    lines = [r.getMessage() for r in caplog.records
             if "pairing_connector_context=unavailable" in r.getMessage()]
    assert lines == ["pairing_connector_context=unavailable reason=authority_missing"]
    assert OWNER not in caplog.text


def test_an_authority_without_the_method_is_reported_as_method_missing(caplog):
    caplog.set_level(logging.WARNING)
    app = SimpleNamespace(state=SimpleNamespace(control_plane_identity_authority=object()))
    assert ctx.schedule_pairing_owner_context(app, OWNER) is False
    lines = [r.getMessage() for r in caplog.records
             if "pairing_connector_context=unavailable" in r.getMessage()]
    assert lines == ["pairing_connector_context=unavailable reason=method_missing"]
