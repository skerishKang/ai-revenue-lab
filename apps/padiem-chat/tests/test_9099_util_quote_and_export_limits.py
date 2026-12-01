"""#9099: verified-only Util quotation limits and existing export contracts."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from padiem_ai_core import pc_tool_limits, tier_limits
from app import claw_routes, util_quote_routes


@pytest.mark.parametrize("authority,expected", [
    ("member", 120),
    ("admin", None),
    ("unknown", 120),
])
def test_quote_limits_probe_fails_closed(monkeypatch, authority, expected):
    async def verified(_request, _uid):
        if authority == "unknown":
            raise RuntimeError("lookup unavailable")
        return pc_tool_limits.ADMIN_LIMITS if authority == "admin" else pc_tool_limits.MEMBER_LIMITS

    monkeypatch.setattr(claw_routes, "verified_pc_tool_limits", verified)
    monkeypatch.setattr(claw_routes, "current_user_id", lambda _request: "owner")
    monkeypatch.setattr(util_quote_routes, "current_user_id", lambda _request: "owner")
    monkeypatch.setattr(util_quote_routes, "auth_ready", lambda _request: True)
    request = SimpleNamespace(headers={"x-padiem-util-limits": "quote"})
    reply = asyncio.run(util_quote_routes.util_quote_preview(request))
    assert reply.status_code == 200
    assert json.loads(reply.body) == {"sender_hint_chars": expected}


@pytest.mark.parametrize("authority,status", [
    ("member", 400),
    ("admin", 200),
    ("unknown", 400),
])
def test_quote_preview_sender_over_member_limit(monkeypatch, authority, status):
    async def verified(_request, _uid):
        if authority == "unknown":
            raise RuntimeError("lookup unavailable")
        return pc_tool_limits.ADMIN_LIMITS if authority == "admin" else pc_tool_limits.MEMBER_LIMITS

    async def body(_request, *, max_bytes):
        assert max_bytes == claw_routes.MAX_MANUAL_INTAKE_BODY_BYTES
        return json.dumps({
            "content": "A4 printer paper 10 boxes",
            "channel": "email",
            "action": "quote",
            "sender_hint": "x" * 121,
        }).encode()

    monkeypatch.setattr(claw_routes, "verified_pc_tool_limits", verified)
    monkeypatch.setattr(claw_routes, "current_user_id", lambda _request: "owner")
    monkeypatch.setattr(claw_routes, "read_bounded_request_body", body)
    request = SimpleNamespace(headers={"content-type": "application/json"})
    reply = asyncio.run(claw_routes.claw_manual_intake_preview(request))
    assert reply.status_code == status
    if status == 400:
        assert json.loads(reply.body)["error"]["code"] == "sender_hint_too_long"
    else:
        assert json.loads(reply.body)["ok"] is True


def test_frontend_verified_admin_and_export_no_app_truncation():
    import shutil
    import subprocess

    node = shutil.which("node")
    assert node, "Node is required for the JS behavior contract"
    static = Path(__file__).parents[1] / "static"
    harness = Path(__file__).parent / "_support" / "util_export_limits_9099.cjs"
    result = subprocess.run(
        [
            node, str(harness), str(static / "util-quote.js"),
            str(static / "util-manifest.js"),
            str(static / "conversation-export.js"),
            str(static / "outputs.js"),
        ],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert result.returncode == 0, result.stderr
    measured = json.loads(result.stdout.strip())
    assert measured["member"] == {
        "maxLength": 120, "valueLength": 120, "requestCount": 1,
        "requestAuthorized": True, "cap": 120,
    }
    assert measured["admin"] == {
        "maxLength": -1, "valueLength": 600, "requestCount": 1,
        "requestAuthorized": True, "cap": None,
    }
    assert measured["answer"] == {
        "preserved": True, "downloads": 1, "revoked": 1,
        "filename": "답변 다운로드 테스트.txt",
    }
    assert measured["conversation"] == {
        "allEntries": True, "downloads": 1, "revoked": 1,
    }
    assert measured["fields"] == {
        "idsPresent": True, "quoteContentMax": 12000, "quoteSenderMax": 120,
    }


def test_table_has_member_sender_and_unbounded_admin():
    assert tier_limits.MEMBER_LIMITS.util_quote_sender_chars == 120
    assert tier_limits.ADMIN_LIMITS.util_quote_sender_chars is None
    assert tier_limits.for_pc_limits(object()).util_quote_sender_chars == 120
