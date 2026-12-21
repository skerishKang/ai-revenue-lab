"""#10034 27·28차: BYOK owner lookup failure answers 503, never a false 401."""
from __future__ import annotations

import pytest

from _support.byok_product_e2e import (
    CUSTOM_KEY,
    OWNER,
    PROVIDER_ID,
    build_app,
    request,
)

ENDPOINTS = (
    ("GET", "/api/chat/custom/credential", None),
    ("PUT", "/api/chat/custom/credential",
     {"provider": PROVIDER_ID, "api_key": CUSTOM_KEY}),
    ("DELETE", f"/api/chat/custom/credential?provider={PROVIDER_ID}", None),
    ("POST", f"/api/chat/custom/credential/restore?provider={PROVIDER_ID}", None),
    ("DELETE", f"/api/chat/custom/credential/permanent?provider={PROVIDER_ID}", None),
    ("GET", f"/api/chat/custom/models?provider={PROVIDER_ID}", None),
    ("GET", f"/api/chat/custom/credential/test?provider={PROVIDER_ID}", None),
    ("POST", "/api/chat/custom/credential/verify",
     {"provider": PROVIDER_ID, "api_key": CUSTOM_KEY}),
    ("POST", "/api/byok/detect", {"key": CUSTOM_KEY}),
    ("POST", "/api/byok/register", {"key": CUSTOM_KEY}),
)


class _BrokenHistory:
    async def get_user(self, _uid):
        raise RuntimeError("history store unavailable")


class _MissingUser:
    async def get_user(self, _uid):
        return None


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path,body", ENDPOINTS)
async def test_history_store_failure_is_503_not_login_required(method, path, body):
    app, _d1, _history, _store, _recorder = build_app()
    app.state.history_store = _BrokenHistory()
    response = await request(app, method, path, uid=OWNER, json_body=body)
    assert response.status_code == 503, response.text
    assert response.json()["error"]["code"] == "custom_credential_unavailable"
    assert "잠시 후" in response.json()["error"]["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path,body", ENDPOINTS)
async def test_signed_out_request_keeps_401_authentication_required(method, path, body):
    app, _d1, _history, _store, _recorder = build_app()
    response = await request(app, method, path, uid=None, json_body=body)
    assert response.status_code == 401, response.text
    assert response.json()["error"]["code"] == "authentication_required"


@pytest.mark.asyncio
async def test_missing_history_store_is_503_not_login_required():
    app, _d1, _history, _store, _recorder = build_app()
    app.state.history_store = None
    response = await request(app, "GET", "/api/chat/custom/credential", uid=OWNER)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "custom_credential_unavailable"


@pytest.mark.asyncio
async def test_missing_user_row_keeps_401_authentication_required():
    app, _d1, _history, _store, _recorder = build_app()
    app.state.history_store = _MissingUser()
    response = await request(app, "GET", "/api/chat/custom/credential", uid=OWNER)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "authentication_required"
