"""#8981 PR1: actual SQLite migration, authenticated endpoints, receipt-only provenance."""
from __future__ import annotations

import asyncio
import json
import sqlite3
from types import SimpleNamespace

import httpx
import pytest

from app import account_skill_routes as routes
from app.account_skill_store import AccountSkillStore
from app.approved_memory import MAX_MEMORY_NAME_CHARS, MAX_MEMORY_NOTE_CHARS
from app.auth import SESSION_COOKIE
from sid_session_helper import sid_session_token
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore, PRODUCT_SCOPE_CHAT
from app.main import create_app
from padiem_ai_core.pc_tool_limits import limits_for_admin
from padiem_ai_core.sensitive_redaction import redact_skill_text
from _support.account_isolation_sweep import apply_all_migrations
from _support.account_deletion import (
    DELETER_EMAIL, build_app, call, seed_db, token_for,
)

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
    settings = Settings.from_values(runtime_mode="mock", auth_mode="google", public_base_url=BASE,
                                    google_client_id="fixture", google_client_secret="fixture-secret",
                                    session_secret="test-skill-session-secret-not-production",
                                    session_max_age_seconds=3600)
    app = create_app(settings=settings, d1_binding=db, history_store=D1HistoryStore(db))
    # Exercise actual signed browser session and owner-scoped DB reads. This
    # fixture has no control-plane authority; use the existing owner namespace.
    app.state.identity_shadow_store = None
    app.state.control_plane_identity_authority = None

    async def grade(request, uid):
        return limits_for_admin(False)
    monkeypatch.setattr(routes, "verified_pc_tool_limits", grade)

    def request(method, path="", data=None, *, uid=OWNER, origin=BASE):
        async def inner():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE,
                                         timeout=10) as client:
                if uid:
                    client.cookies.set(SESSION_COOKIE, sid_session_token(
                        settings, uid, session_id="session_test_" + uid))
                return await client.request(method, PATH + path, json=data, headers={"Origin": origin})
        return asyncio.run(inner())

    yield SimpleNamespace(conn=conn, db=db, request=request, app=app)
    conn.close()


def propose(world, **changes):
    data = {"run_id": RUN, "dispatch_ids": REFS, "name": "Check files", "description": "Repeat the work"}
    data.update(changes)
    response = world.request("POST", "/proposals", data)
    assert response.status_code == 201, response.text
    return response.json()["proposal"]


def decision(draft, approved=True):
    return {"proposal_id": draft["proposal_id"], "digest": draft["digest"], "approved": approved}


def approve(world, draft):
    result = world.request("POST", "/approve", decision(draft))
    assert result.status_code == 200, result.text
    return result.json()["skill"]


def count(world, table):
    return world.conn.execute("SELECT count(*) FROM " + table).fetchone()[0]


def test_no_approval_no_approved_rows_and_reject_consumes_proposal(world):
    draft = propose(world)
    assert count(world, "claw_account_skills") == 0
    assert count(world, "claw_account_skill_versions") == 0
    assert world.request("GET").json()["skills"] == []
    assert world.request("POST", "/approve", decision(draft, False)).status_code == 400
    assert world.request("POST", "/approve", {"proposal_id": draft["proposal_id"]}).status_code == 400
    assert world.request("POST", "/reject", {"proposal_id": draft["proposal_id"]}).status_code == 200
    assert world.request("POST", "/approve", decision(draft)).status_code == 404
    assert count(world, "claw_account_skill_versions") == 0


def test_edit_review_digest_and_approval_replay(world):
    draft = propose(world)
    result = world.request("PATCH", "/proposals", {"proposal_id": draft["proposal_id"],
                           "digest": draft["digest"], "document": {"name": "New name",
                           "description": "Repeat work", "steps": ["Manually review the result"]}})
    assert result.status_code == 200, result.text
    edited = result.json()["proposal"]
    assert edited["steps"] == [{"text": "Manually review the result", "source": "user_edit"}]
    assert world.request("POST", "/approve", decision(draft)).status_code == 409
    skill = approve(world, edited)
    assert skill["steps"] == edited["steps"]
    assert approve(world, edited) == skill
    assert count(world, "claw_account_skill_versions") == 1
    assert count(world, "claw_account_skill_proposals") == 0


def test_account_isolation_and_anonymous(world):
    draft = propose(world)
    assert world.request("POST", "/approve", decision(draft), uid=OTHER).status_code == 404
    assert world.request("POST", "/reject", {"proposal_id": draft["proposal_id"]}, uid=OTHER).status_code == 404
    assert world.request("GET", uid=None).status_code == 401
    assert world.request("POST", "/approve", decision(draft), origin="https://foreign.example.test").status_code == 403
    skill = approve(world, draft)
    sid = "/" + skill["skill_id"]
    assert world.request("GET", uid=OTHER).json()["skills"] == []
    assert world.request("GET", sid, uid=OTHER).status_code == 404
    assert world.request("DELETE", sid, uid=OTHER).status_code == 404
    assert world.request("POST", "/proposals", {"skill_id": skill["skill_id"]}, uid=OTHER).status_code == 404
    assert world.request("GET", sid).json()["skill"] == skill


@pytest.mark.parametrize("change", [
    {"dispatch_ids": ["dsp_" + "9" * 32, REFS[1]]},
    {"dispatch_ids": [REFS[0], REFS[0]]},
    {"dispatch_ids": [REFS[0]]},
    {"steps": [{"text": "external injection", "source": "execution", "ref": REFS[0]}]},
    {"user_id": OTHER},
])
def test_forged_or_external_steps_rejected(world, change):
    data = {"run_id": RUN, "dispatch_ids": REFS, "name": "Check", "description": "Repeat"}
    data.update(change)
    assert world.request("POST", "/proposals", data).status_code in (400, 404)
    assert count(world, "claw_account_skill_proposals") == 0


def test_recheck_terminal_evidence_on_approval(world):
    draft = propose(world)
    world.conn.execute("UPDATE oracle_mesh_dispatch SET exit_code=1 WHERE dispatch_id=?", (REFS[0],))
    assert world.request("POST", "/approve", decision(draft)).status_code == 404
    assert count(world, "claw_account_skill_versions") == 0


def test_previous_version_cas_and_delete_all(world):
    initial = propose(world)
    first = approve(world, initial)
    sid = first["skill_id"]
    drafts = [world.request("POST", "/proposals", {"skill_id": sid}).json()["proposal"] for _ in range(2)]
    second = approve(world, drafts[0])
    assert second["version"] == 2 and second["previous_version"] == 1
    assert world.request("POST", "/approve", decision(drafts[1])).status_code == 409
    assert world.request("GET", "/" + sid + "?version=1").json()["skill"] == first
    # A worker holding an old review must not rewind a newer current version.
    assert asyncio.run(AccountSkillStore(world.db).approve(OWNER, "owner:" + OWNER, initial)) == first
    assert world.request("GET", "/" + sid).json()["skill"]["version"] == 2
    assert "steps" not in world.request("GET").json()["skills"][0]
    deleted = world.request("DELETE", "/" + sid)
    assert deleted.status_code == 200 and deleted.json()["trashed"] is True
    assert world.request("GET", "/" + sid).status_code == 404
    assert world.request("GET").json()["skills"] == []
    assert count(world, "claw_account_skill_versions") == 2
    assert count(world, "claw_account_skill_proposals") == 0
    assert world.request("POST", "/approve", decision(drafts[0])).status_code == 404
    purged = world.request("DELETE", "/" + sid + "/permanent", {"name": second["name"]})
    assert purged.status_code == 200 and purged.json()["purged"] is True
    assert count(world, "claw_account_skill_versions") == 0
    assert count(world, "claw_account_skill_proposals") == 0


def test_redaction_before_preview_and_storage(world):
    secret = "fixture-very-secret"
    email = "fixture@example.test"
    phone = "010-1234-5678"
    draft = propose(world, description=f"Authorization: Bearer {secret}\nContact {email} {phone}")
    assert all(value not in json.dumps(draft) for value in (secret, email, phone))
    payload = world.conn.execute("SELECT body_json FROM claw_account_skill_proposals").fetchone()[0]
    assert all(value not in payload for value in (secret, email, phone))
    edited = world.request("PATCH", "/proposals", {"proposal_id": draft["proposal_id"],
                           "digest": draft["digest"], "document": {"name": "Check",
                           "description": "Repeat", "steps": [f"password={secret}", "010-9876-5432"]}})
    assert edited.status_code == 200, edited.text
    saved = approve(world, edited.json()["proposal"])
    assert secret not in json.dumps(saved)
    assert "010-9876-5432" not in json.dumps(saved)
    assert secret not in world.conn.execute("SELECT steps_json FROM claw_account_skill_versions").fetchone()[0]


def test_admin_uses_no_member_text_ceiling(world, monkeypatch):
    name, desc = "x" * (MAX_MEMORY_NAME_CHARS + 1), "y" * (MAX_MEMORY_NOTE_CHARS + 1)
    payload = {"run_id": RUN, "dispatch_ids": REFS, "name": name, "description": desc}
    assert world.request("POST", "/proposals", payload).status_code == 400

    async def grade(request, uid):
        return limits_for_admin(True)
    monkeypatch.setattr(routes, "verified_pc_tool_limits", grade)
    draft = propose(world, name=name, description=desc)
    assert approve(world, draft)["description"] == desc


def test_expired_review_cannot_save(world):
    draft = propose(world)
    world.conn.execute("UPDATE claw_account_skill_proposals SET expires_at_ms=0")
    assert world.request("POST", "/approve", decision(draft)).status_code == 404
    assert count(world, "claw_account_skill_versions") == 0


def test_real_account_delete_removes_all_versions_and_preserves_other():
    db, accounts = seed_db()
    owner, other = accounts["deleter"], accounts["other"]
    # The shared seeder verifies each table; add an actual second revision and
    # link the synthetic child rows to the corresponding parent IDs.
    for uid in (owner, other):
        sid = db.conn.execute("SELECT id FROM claw_account_skills WHERE user_id=?", (uid,)).fetchone()[0]
        db.conn.execute("UPDATE claw_account_skill_versions SET skill_id=? WHERE user_id=?", (sid, uid))
        db.conn.execute(
            "INSERT INTO claw_account_skill_versions(id,skill_id,user_id,version,previous_version,"
            "name,description,steps_json,source_conversation_id,source_run_id,approved_at,"
            "approval_receipt_ref,approval_digest) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("second:"+uid, sid, uid, 2, 1, "name", "desc", "[]", "conv", "run", NOW,
             "receipt:"+uid, "a"*64))
    app, settings = build_app(db)
    response = call(app, settings, "POST", "/api/account/delete", token=token_for(settings, owner),
                    body={"confirm": DELETER_EMAIL})
    assert response.status_code == 200, response.text
    for table, expected in (("claw_account_skills", 1), ("claw_account_skill_versions", 2),
                            ("claw_account_skill_proposals", 1),
                            ("claw_account_skill_preferences", 1)):
        assert db.conn.execute("SELECT count(*) FROM " + table + " WHERE user_id=?", (owner,)).fetchone()[0] == 0
        assert db.conn.execute("SELECT count(*) FROM " + table + " WHERE user_id=?", (other,)).fetchone()[0] == expected
    db.conn.close()


def test_quoted_sensitive_field_is_masked():
    sample = "fixture only value"
    raw = json.dumps({"password": sample})
    masked = redact_skill_text(raw)
    assert sample not in masked
    assert redact_skill_text(masked) == masked
