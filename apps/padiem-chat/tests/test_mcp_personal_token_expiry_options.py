"""Personal token expiry choices and backward-compatible default."""
from datetime import datetime, timedelta

import pytest

from app.mcp_gateway_store import D1McpGatewayStore
from _support.account_selection import BASE, client_for, session
from _support.mcp_gateway_account import DEVICE, FAKE_SECRET, account_app, setup


@pytest.mark.asyncio
@pytest.mark.parametrize("days", [30, 90, 365])
async def test_selected_lifetime_is_persisted(days):
    db, owner, _, store = setup()
    app = account_app(db, owner, store)
    async with client_for(app) as client:
        client.cookies.update(session(app, owner))
        response = await client.post("/api/account/mcp/tokens", headers={"Origin": BASE},
                                     json={"name": "fixture", "device_id": DEVICE, "expires_in_days": days})
        assert response.status_code == 201
        issued = response.json()
        row = db.conn.execute("SELECT created_at, expires_at FROM padiem_mcp_tokens WHERE id = ?", (issued["id"],)).fetchone()
        assert datetime.fromisoformat(row["expires_at"]) - datetime.fromisoformat(row["created_at"]) == timedelta(days=days)
        listed = await client.get("/api/account/mcp/tokens")
        assert listed.status_code == 200
        assert issued["token"] not in listed.text
        assert listed.json()["tokens"][0]["expires_at"] == row["expires_at"]


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [0, 1, 31, 366, -1, True, None, "90", [], {}])
async def test_unapproved_expiry_rejected_as_bad_request(invalid):
    db, owner, _, store = setup()
    app = account_app(db, owner, store)
    async with client_for(app) as client:
        client.cookies.update(session(app, owner))
        response = await client.post("/api/account/mcp/tokens", headers={"Origin": BASE},
                                     json={"name": "fixture", "device_id": DEVICE, "expires_in_days": invalid})
        assert response.status_code == 400
        assert not db.conn.execute("SELECT id FROM padiem_mcp_tokens").fetchall()


@pytest.mark.asyncio
@pytest.mark.parametrize("configured,expected", [(None, 90), (45, 45)])
async def test_legacy_body_uses_configured_default(configured, expected):
    db, owner, _, _ = setup()
    store = D1McpGatewayStore(db, secret_factory=lambda: FAKE_SECRET, pat_ttl_days=configured)
    app = account_app(db, owner, store)
    async with client_for(app) as client:
        client.cookies.update(session(app, owner))
        response = await client.post("/api/account/mcp/tokens", headers={"Origin": BASE},
                                     json={"name": "fixture", "device_id": DEVICE})
        assert response.status_code == 201
        result = response.json()
        assert datetime.fromisoformat(result["expires_at"]) - datetime.fromisoformat(result["created_at"]) == timedelta(days=expected)
