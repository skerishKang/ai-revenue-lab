"""Regression tests for conditional MCP last-use writes (#9315)."""
from datetime import timedelta

import pytest

from _support.mcp_gateway_account import NOW, issued, setup
from app.mcp_gateway_store import MCP_LAST_USED_REFRESH_SECONDS


def token_updates(statements):
    return [s for s in statements if s.lstrip().upper().startswith(
        "UPDATE PADIEM_MCP_TOKENS SET LAST_USED_AT=")]


@pytest.mark.asyncio
async def test_repeated_authentication_does_not_write_last_use_within_interval():
    db, owner, _, store = setup()
    token, identity = await issued(store, owner)
    statements = []
    db.conn.set_trace_callback(statements.append)
    try:
        for seconds in (0, 1, MCP_LAST_USED_REFRESH_SECONDS - 1):
            assert await store.authenticate(
                token["token"], now=NOW + timedelta(seconds=seconds)) == identity
        assert token_updates(statements) == []
        assert (await store.list_tokens(user_id=owner))[0]["last_used_at"] == "2026-11-01T00:00:00.000Z"
        later = NOW + timedelta(seconds=MCP_LAST_USED_REFRESH_SECONDS + 1)
        assert await store.authenticate(token["token"], now=later) == identity
        assert len(token_updates(statements)) == 1
        assert (await store.list_tokens(user_id=owner))[0]["last_used_at"] == "2026-11-01T00:01:01.000Z"
        assert await store.authenticate(token["token"], now=later) == identity
        assert len(token_updates(statements)) == 1
    finally:
        db.conn.set_trace_callback(None)


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", ["revoked", "expired"])
async def test_recent_last_use_does_not_cache_token_validity(invalid):
    db, owner, _, store = setup()
    token, _ = await issued(store, owner)
    if invalid == "revoked":
        assert await store.revoke_token(user_id=owner, token_id=token["id"], now=NOW)
    else:
        db.conn.execute("UPDATE padiem_mcp_tokens SET expires_at=? WHERE id=?",
                        ("2026-11-01T00:00:01.000Z", token["id"]))
    statements = []
    db.conn.set_trace_callback(statements.append)
    try:
        assert await store.authenticate(token["token"], now=NOW + timedelta(seconds=2)) is None
        assert token_updates(statements) == []
    finally:
        db.conn.set_trace_callback(None)


@pytest.mark.asyncio
async def test_revocation_between_select_and_refresh_is_rechecked(monkeypatch):
    db, owner, _, store = setup()
    token, _ = await issued(store, owner)
    run = store._run

    async def revoke_before_refresh(sql, *args):
        if sql.startswith("UPDATE padiem_mcp_tokens SET last_used_at="):
            db.conn.execute("UPDATE padiem_mcp_tokens SET revoked_at=? WHERE id=?",
                            ("2026-11-01T00:01:00.000Z", token["id"]))
        return await run(sql, *args)

    monkeypatch.setattr(store, "_run", revoke_before_refresh)
    assert await store.authenticate(
        token["token"], now=NOW + timedelta(seconds=MCP_LAST_USED_REFRESH_SECONDS + 1)) is None
    assert (await store.list_tokens(user_id=owner))[0]["last_used_at"] == "2026-11-01T00:00:00.000Z"
