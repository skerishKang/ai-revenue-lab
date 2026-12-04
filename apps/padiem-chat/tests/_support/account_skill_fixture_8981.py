"""Reusable actual-session and terminal-receipt world for account skill tests.

This file is support code, not a test file: tests do not import one another.
"""
from __future__ import annotations

import asyncio
import sqlite3
from types import SimpleNamespace

import httpx
import pytest

from app import account_skill_routes as routes
from app.auth import SESSION_COOKIE
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore, PRODUCT_SCOPE_CHAT
from app.main import create_app
from padiem_ai_core.pc_tool_limits import limits_for_admin
from sid_session_helper import sid_session_token
from _support.account_isolation_sweep import apply_all_migrations

OWNER = "usr_" + "a" * 32
OTHER = "usr_" + "b" * 32
RUN = "run_" + "a" * 24
CONV = "chat_" + "c" * 32
REFS = ["dsp_" + ch * 32 for ch in ("a", "b")]
NOW = "2026-12-04T00:00:00Z"
BASE = "https://chat.example.test"
PATH = "/api/claw/skills"


def seed_execution(conn):
    conn.execute(
        "INSERT INTO conversations(id,user_id,title,created_at,updated_at,product_scope) VALUES(?,?,?,?,?,?)",
        (CONV, OWNER, "test", NOW, NOW, PRODUCT_SCOPE_CHAT))
    conn.execute(
        "INSERT INTO claw_run_history(id,user_id,run_id,channel,action,title,status,created_at,updated_at,"
        "conversation_id,workspace_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        ("history-test", OWNER, RUN, "web", "pc", "test", "completed", NOW, NOW, CONV, "owner:" + OWNER))
    for ref, kind in zip(REFS, ("command", "read")):
        conn.execute(
            "INSERT INTO oracle_mesh_dispatch(dispatch_id,user_id,run_id,command_id,tool_request_ref,"
            "request_id,revision_ref,request_fingerprint,account_ref,workspace_ref,device_id,node_ref,"
            "root_ref,path_relative,file_path,state,result_sha256,result_bytes,expires_at,created_at,"
            "kind,termination,exit_code,tool_call_ref) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ref, OWNER, RUN, ref, ref, ref, ref, ref, "account", "workspace", "device", "node",
             "root", "relative", "file", "done", "a" * 64, 1, NOW, NOW, kind, "exited", 0, ref))


@pytest.fixture
def world(monkeypatch):
    conn = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    apply_all_migrations(SimpleNamespace(conn=conn))
    for uid in (OWNER, OTHER):
        conn.execute(
            "INSERT INTO users(id,auth_provider,provider_subject,email,created_at,updated_at) VALUES(?,?,?,?,?,?)",
            (uid, "google", uid, uid + "@example.test", NOW, NOW))
    seed_execution(conn)
    db = SqliteD1(conn)
    settings = Settings.from_values(
        runtime_mode="mock", auth_mode="google", public_base_url=BASE,
        google_client_id="fixture", google_client_secret="fixture-secret",
        session_secret="test-skill-session-secret-not-production",
        session_max_age_seconds=3600,
    )
    app = create_app(settings=settings, d1_binding=db, history_store=D1HistoryStore(db))
    app.state.identity_shadow_store = None
    app.state.control_plane_identity_authority = None

    async def grade(request, uid):
        return limits_for_admin(False)

    monkeypatch.setattr(routes, "verified_pc_tool_limits", grade)

    def request(method, path="", data=None, *, uid=OWNER, origin=BASE):
        async def inner():
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=BASE, timeout=10,
            ) as client:
                if uid:
                    client.cookies.set(
                        SESSION_COOKIE,
                        sid_session_token(settings, uid, session_id="session_test_" + uid),
                    )
                return await client.request(
                    method, PATH + path, json=data, headers={"Origin": origin},
                )
        return asyncio.run(inner())

    yield SimpleNamespace(conn=conn, db=db, request=request, app=app)
    conn.close()


def propose(world, **changes):
    data = {
        "run_id": RUN, "dispatch_ids": REFS,
        "name": "Check files", "description": "Repeat the work",
    }
    data.update(changes)
    response = world.request("POST", "/proposals", data)
    assert response.status_code == 201, response.text
    return response.json()["proposal"]


def approve(world, draft):
    response = world.request("POST", "/approve", {
        "proposal_id": draft["proposal_id"],
        "digest": draft["digest"],
        "approved": True,
    })
    assert response.status_code == 200, response.text
    return response.json()["skill"]
