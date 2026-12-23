"""#261223: the external AI settings screen gets the server's recommended address.

The server already knows the connector address (mcp_connector_address.py). The
existing settings response carries it as one extra value only when the
deployment named that address; with no named address the screen keeps showing
the browser origin's /api/mcp. The consent page defaults match the Korean text
the page actually displays.
"""
from __future__ import annotations

import json

import pytest

from app.mcp_connector_address import ConnectorAddress
from app.mcp_gateway_account_routes import MCP_TOKENS_PATH
from _support.account_selection import client_for, session
from _support.locale_source import consent_html
from _support.mcp_gateway_account import (
    FAKE_SECRET, account_app, issued, setup,
)
from _support.mcp_oauth_consent import locale_phrases

RECOMMENDED = "https://mcp.padiem.net/api/mcp"


@pytest.mark.asyncio
async def test_settings_response_has_the_recommended_address_only_when_configured():
    db, owner, _other, store = setup()
    app = account_app(db, owner, store)
    async with client_for(app) as client:
        client.cookies.update(session(app, owner))
        plain = (await client.get(MCP_TOKENS_PATH)).json()
        assert plain["ok"] is True
        assert "recommended_endpoint" not in plain
        app.state.mcp_connector_address = ConnectorAddress("https://mcp.padiem.net", True)
        configured = (await client.get(MCP_TOKENS_PATH)).json()
        assert configured["recommended_endpoint"] == RECOMMENDED
        assert configured["tokens"] == []


@pytest.mark.asyncio
async def test_settings_response_never_carries_tokens_or_secrets(caplog):
    db, owner, _other, store = setup()
    app = account_app(db, owner, store)
    app.state.mcp_connector_address = ConnectorAddress("https://mcp.padiem.net", True)
    token, _identity = await issued(store, owner)
    async with client_for(app) as client:
        client.cookies.update(session(app, owner))
        response = await client.get(MCP_TOKENS_PATH)
    raw = response.text
    body = response.json()
    assert response.status_code == 200
    assert body["recommended_endpoint"] == RECOMMENDED
    assert token["token"] not in raw
    assert token["token"] not in caplog.text
    assert FAKE_SECRET not in raw and FAKE_SECRET not in caplog.text
    assert "token_sha256" not in raw
    assert all("token" not in row for row in body["tokens"])
    assert json.loads(raw)["tokens"] == body["tokens"]


def test_consent_page_default_text_matches_the_korean_copy_shown_on_screen():
    html = consent_html()
    title = locale_phrases("mcp-oauth-title")["ko"]
    assert title
    assert f"<title>{title}</title>" in html
    for key in ("mcp-oauth-title", "mcp-oauth-approve", "mcp-oauth-scope-pc",
                "mcp-oauth-capability"):
        phrase = locale_phrases(key)["ko"]
        assert phrase, key
        assert f'data-locale-key="{key}">{phrase}<' in html, key
