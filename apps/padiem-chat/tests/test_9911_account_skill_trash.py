"""#9911 accounts skills: deleting moves the skill to a 30-day trash.

Real migrated schema, signed browser sessions and the real route handlers.
Trashed skills leave lists, search, conversation reference lookup and usage
recording; restore needs the owner and a fresh window; permanent deletion
requires the skill name and leaves no rows behind. The daily purge claims
expired rows and releases claims on failure.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from padiem_ai_core.pc_tool_limits import limits_for_admin

from app import account_skill_revision as revision
from app import account_skill_routes as routes
from app import account_skill_search as search
from app.account_skill_store import AccountSkillStore
from app.account_skill_trash_purge import purge_expired_account_skills
from _support.account_skill_fixture_8981 import (
    NOW, OWNER, OTHER, RUN, approve, propose, world,
)

NOW_DT = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc)
OLD = "2026-11-01T00:00:00Z"
RECENT = "2026-12-10T00:00:00Z"
STALE_CLAIM = "2026-12-17T09:00:00Z"
FRESH_CLAIM = "2026-12-17T11:30:00Z"


def _count(world, table, where="", *args):
    sql = "SELECT count(*) FROM " + table + (" WHERE " + where if where else "")
    return world.conn.execute(sql, args).fetchone()[0]


def _scalar(world, sql, *args):
    return world.conn.execute(sql, args).fetchone()[0]


def _fake_request(world):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        account_data_db=world.db,
        settings=SimpleNamespace(auth_mode="google"),
        history_store=world.app.state.history_store,
    )))


def test_delete_trashes_skill_hides_live_reads_and_discards_pending_review(world):
    skill = approve(world, propose(world, name="Check files"))
    sid = skill["skill_id"]
    draft = world.request("POST", "/proposals", {"skill_id": sid}).json()["proposal"]
    response = world.request("DELETE", "/" + sid)
    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True, "deleted": True, "trashed": True}
    assert _scalar(world, "SELECT deleted_at FROM claw_account_skills WHERE id=?", sid)
    assert _count(world, "claw_account_skill_versions", "skill_id=?", sid) == 1
    assert _count(world, "claw_account_skill_proposals", "user_id=?", OWNER) == 0
    assert world.request("GET").json()["skills"] == []
    assert world.request("GET", "/" + sid).status_code == 404
    assert world.request("GET", "/" + sid + "?view=versions").status_code == 404
    assert world.request("GET", "?query=Check%20files").json()["matches"] == []
    assert world.request("PATCH", "/" + sid, {"enabled": False}).status_code == 404
    assert world.request("POST", "/approve", {
        "proposal_id": draft["proposal_id"], "digest": draft["digest"], "approved": True,
    }).status_code == 404


def test_trash_list_is_owner_scoped_restore_brings_same_skill_back(world):
    skill = approve(world, propose(world, name="Check files"))
    sid = skill["skill_id"]
    assert world.request("DELETE", "/" + sid).status_code == 200
    trashed = world.request("GET", "?trashed=1")
    assert trashed.status_code == 200, trashed.text
    rows = trashed.json()["skills"]
    assert [row["skill_id"] for row in rows] == [sid]
    assert rows[0]["name"] == "Check files"
    assert rows[0]["deleted_at"]
    assert "steps" not in rows[0]
    assert world.request("GET", "?trashed=1", uid=OTHER).json()["skills"] == []
    assert world.request("POST", "/" + sid + "/restore", uid=OTHER).status_code == 404
    restored = world.request("POST", "/" + sid + "/restore")
    assert restored.status_code == 200, restored.text
    body = restored.json()
    assert body["restored"] is True and body["skill"]["skill_id"] == sid
    assert world.request("GET").json()["skills"][0]["skill_id"] == sid
    assert world.request("GET", "/" + sid).json()["skill"] == skill
    assert world.request("GET", "?trashed=1").json()["skills"] == []
    assert world.request("POST", "/" + sid + "/restore").status_code == 404


def test_trash_list_paginates_with_cursor(world):
    first = approve(world, propose(world, name="First"))
    second = approve(world, propose(world, name="Second"))
    for skill in (first, second):
        assert world.request("DELETE", "/" + skill["skill_id"]).status_code == 200
    page = world.request("GET", "?trashed=1&limit=1")
    assert page.status_code == 200, page.text
    data = page.json()
    assert len(data["skills"]) == 1 and data["next_cursor"]
    rest = world.request("GET", "?trashed=1&limit=1&cursor=" + data["next_cursor"]).json()
    assert len(rest["skills"]) == 1 and rest["next_cursor"] is None
    assert {data["skills"][0]["skill_id"], rest["skills"][0]["skill_id"]} == {
        first["skill_id"], second["skill_id"]}


def test_restore_refuses_expired_and_purging_trash(world):
    skill = approve(world, propose(world))
    sid = skill["skill_id"]
    assert world.request("DELETE", "/" + sid).status_code == 200
    store = AccountSkillStore(world.db)
    now = datetime.now(timezone.utc)
    expired = (now - timedelta(days=31)).strftime("%Y-%m-%dT%H:%M:%SZ")
    recent = (now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    world.conn.execute("UPDATE claw_account_skills SET deleted_at=? WHERE id=?", (expired, sid))
    assert asyncio.run(store.restore(OWNER, sid)) is False
    assert world.request("POST", "/" + sid + "/restore").status_code == 404
    assert _scalar(world, "SELECT deleted_at FROM claw_account_skills WHERE id=?", sid) == expired
    world.conn.execute("UPDATE claw_account_skills SET deleted_at=? WHERE id=?", (recent, sid))
    assert asyncio.run(store.mark_skill_purging(OWNER, sid)) is not None
    assert asyncio.run(store.restore(OWNER, sid)) is False
    assert world.request("POST", "/" + sid + "/restore").status_code == 404
    assert asyncio.run(store.unmark_skill_purging(OWNER, sid)) is True
    assert asyncio.run(store.restore(OWNER, sid)) is True
    assert world.request("GET", "/" + sid).json()["skill"]["skill_id"] == sid


def test_permanent_delete_requires_exact_name_owner_and_claim(world):
    skill = approve(world, propose(world, name="Check files"))
    sid = skill["skill_id"]
    world.conn.execute(
        "INSERT INTO claw_account_skill_usage "
        "(user_id,run_id,skill_id,used_version,corrective_request,created_at) "
        "VALUES (?,?,?,?,?,?)", (OWNER, RUN, sid, 1, 0, NOW))
    assert world.request("DELETE", "/" + sid).status_code == 200
    missing = world.request("DELETE", "/" + sid + "/permanent", {})
    assert missing.status_code == 400
    assert missing.json()["error"]["code"] == "invalid_skill_payload"
    wrong = world.request("DELETE", "/" + sid + "/permanent", {"name": "Other"})
    assert wrong.status_code == 400
    assert wrong.json()["error"]["code"] == "skill_name_confirmation_failed"
    foreign = world.request("DELETE", "/" + sid + "/permanent",
                            {"name": "Check files"}, uid=OTHER)
    assert foreign.status_code == 404
    assert _count(world, "claw_account_skills", "id=?", sid) == 1
    store = AccountSkillStore(world.db)
    assert asyncio.run(store.mark_skill_purging(OWNER, sid)) is not None
    busy = world.request("DELETE", "/" + sid + "/permanent", {"name": "Check files"})
    assert busy.status_code == 409
    assert busy.json()["error"]["code"] == "skill_purge_in_progress"
    assert asyncio.run(store.unmark_skill_purging(OWNER, sid)) is True
    purged = world.request("DELETE", "/" + sid + "/permanent", {"name": "Check files"})
    assert purged.status_code == 200, purged.text
    assert purged.json()["purged"] is True
    assert world.request("GET", "/" + sid).status_code == 404
    assert world.request("GET", "?trashed=1").json()["skills"] == []
    for table in ("claw_account_skills", "claw_account_skill_versions",
                  "claw_account_skill_usage", "claw_account_skill_proposals"):
        assert _count(world, table, "user_id=?", OWNER) == 0
    live = approve(world, propose(world, name="Still live"))
    assert world.request("DELETE", "/" + live["skill_id"] + "/permanent",
                         {"name": "Still live"}).status_code == 404


def test_expired_purge_removes_old_trash_reclaims_stale_and_skips_fresh_claim(world):
    old = approve(world, propose(world, name="Old"))
    stale = approve(world, propose(world, name="Stale"))
    fresh = approve(world, propose(world, name="Fresh claim"))
    recent = approve(world, propose(world, name="Recent"))
    ids = {key: item["skill_id"] for key, item in (
        ("old", old), ("stale", stale), ("fresh", fresh), ("recent", recent))}
    for sid in ids.values():
        assert world.request("DELETE", "/" + sid).status_code == 200
    world.conn.execute(
        "INSERT INTO claw_account_skill_usage "
        "(user_id,run_id,skill_id,used_version,corrective_request,created_at) "
        "VALUES (?,?,?,?,?,?)", (OWNER, RUN, ids["old"], 1, 0, NOW))
    world.conn.execute(
        "UPDATE claw_account_skills SET deleted_at=? WHERE id IN (?,?,?,?)",
        (OLD, ids["old"], ids["stale"], ids["fresh"], ids["recent"]))
    world.conn.execute(
        "UPDATE claw_account_skills SET purging_at=? WHERE id=?", (STALE_CLAIM, ids["stale"]))
    world.conn.execute(
        "UPDATE claw_account_skills SET purging_at=? WHERE id=?", (FRESH_CLAIM, ids["fresh"]))
    world.conn.execute(
        "UPDATE claw_account_skills SET deleted_at=? WHERE id=?", (RECENT, ids["recent"]))
    counts = asyncio.run(purge_expired_account_skills(world.db, now=NOW_DT))
    assert counts == {"skills": 2, "versions": 2, "usage": 1, "proposals": 0, "failed_keys": 0}
    for key in ("old", "stale"):
        sid = ids[key]
        assert _count(world, "claw_account_skills", "id=?", sid) == 0
        assert _count(world, "claw_account_skill_versions", "skill_id=?", sid) == 0
    assert _count(world, "claw_account_skill_usage", "user_id=?", OWNER) == 0
    assert _count(world, "claw_account_skills", "id=?", ids["fresh"]) == 1
    assert _scalar(world, "SELECT purging_at FROM claw_account_skills WHERE id=?",
                   ids["fresh"]) == FRESH_CLAIM
    assert _count(world, "claw_account_skills", "id=?", ids["recent"]) == 1
    assert _count(world, "claw_account_skill_versions", "skill_id=?", ids["recent"]) == 1


def test_purge_failure_reports_failed_key_and_releases_claim(world):
    skill = approve(world, propose(world))
    sid = skill["skill_id"]
    assert world.request("DELETE", "/" + sid).status_code == 200
    world.conn.execute("UPDATE claw_account_skills SET deleted_at=? WHERE id=?", (OLD, sid))

    class FailingBinding:
        def prepare(self, sql):
            if "DELETE FROM claw_account_skill_versions" in sql:
                class Bad:
                    def bind(self, *args):
                        return self

                    async def run(self):
                        raise RuntimeError("storage down")
                return Bad()
            return world.db.prepare(sql)

    result = asyncio.run(purge_expired_account_skills(FailingBinding(), now=NOW_DT))
    assert result["failed_keys"] == 1 and result["skills"] == 0
    assert _count(world, "claw_account_skills", "id=?", sid) == 1
    assert _scalar(world, "SELECT purging_at FROM claw_account_skills WHERE id=?", sid) is None


def test_trashed_skill_leaves_reference_lookup_and_usage_recording(world, monkeypatch):
    skill = approve(world, propose(world, name="Check files"))
    sid = skill["skill_id"]

    async def grade(request, uid):
        return limits_for_admin(False)

    monkeypatch.setattr(search, "verified_pc_tool_limits", grade)
    monkeypatch.setattr(search, "auth_ready", lambda request: True)
    monkeypatch.setattr(search, "current_user_id", lambda request: OWNER)
    fake = _fake_request(world)
    select = {"account_skill": {"mode": "select", "skill_id": sid}}
    error, selected = asyncio.run(search.lookup_for_request(fake, select, "Check files"))
    assert error is None and selected["id"] == sid and selected["context"]

    assert world.request("DELETE", "/" + sid).status_code == 200
    error, selected = asyncio.run(search.lookup_for_request(fake, select, "Check files"))
    assert selected is None and error.status_code == 404
    assert error.body.decode("utf-8").find("skill_not_found") >= 0
    error, selected = asyncio.run(search.lookup_for_request(fake, {}, "Check files"))
    assert error is None and selected is None
    assert world.request("GET", "?query=Check%20files").json()["matches"] == []

    monkeypatch.setattr(revision, "auth_ready", lambda request: True)
    monkeypatch.setattr(revision, "current_user_id", lambda request: OWNER)
    asyncio.run(revision.record_used_skill(
        fake, {"id": sid, "version": skill["version"]}, "run_" + "e" * 24, "Check files"))
    assert _count(world, "claw_account_skill_usage", "user_id=?", OWNER) == 0


def test_store_without_trash_methods_answers_503_and_never_hard_deletes(world, monkeypatch):
    skill = approve(world, propose(world, name="Check files"))
    sid = skill["skill_id"]
    hard_deleted = []

    class LegacyStore:
        def __init__(self, db):
            self.db = db

        async def delete(self, uid, sid_arg):
            hard_deleted.append((uid, sid_arg))
            return True

    monkeypatch.setattr(routes, "AccountSkillStore", LegacyStore)
    response = world.request("DELETE", "/" + sid)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "skill_trash_unavailable"
    for method, path, data in (
        ("GET", "?trashed=1", None),
        ("POST", "/" + sid + "/restore", None),
        ("DELETE", "/" + sid + "/permanent", {"name": "Check files"}),
    ):
        answer = world.request(method, path, data)
        assert answer.status_code == 503, (path, answer.text)
        assert answer.json()["error"]["code"] == "skill_trash_unavailable"
    assert hard_deleted == []
    assert _count(world, "claw_account_skills", "id=?", sid) == 1
    assert _scalar(world, "SELECT deleted_at FROM claw_account_skills WHERE id=?", sid) is None


def test_account_deletion_removes_trashed_skills_and_keeps_other_account():
    from _support.account_deletion import (
        DELETER_EMAIL, build_app, call, seed_db, token_for,
    )

    db, accounts = seed_db()
    deleted, other = accounts["deleter"], accounts["other"]
    for uid in (deleted, other):
        sid = db.conn.execute(
            "SELECT id FROM claw_account_skills WHERE user_id=?", (uid,)).fetchone()[0]
        db.conn.execute("UPDATE claw_account_skill_versions SET skill_id=? WHERE user_id=?", (sid, uid))
        db.conn.execute("UPDATE claw_account_skill_usage SET skill_id=? WHERE user_id=?", (sid, uid))
        db.conn.execute(
            "UPDATE claw_account_skills SET deleted_at=?,purging_at=? WHERE id=?", (NOW, NOW, sid))
    app, settings = build_app(db)
    response = call(
        app, settings, "POST", "/api/account/delete",
        token=token_for(settings, deleted), body={"confirm": DELETER_EMAIL},
    )
    assert response.status_code == 200, response.text
    for table in ("claw_account_skills", "claw_account_skill_versions",
                  "claw_account_skill_usage", "claw_account_skill_proposals",
                  "claw_account_skill_preferences"):
        assert db.conn.execute(
            "SELECT count(*) FROM " + table + " WHERE user_id=?", (deleted,),
        ).fetchone()[0] == 0
        assert db.conn.execute(
            "SELECT count(*) FROM " + table + " WHERE user_id=?", (other,),
        ).fetchone()[0] >= 1
    db.conn.close()
