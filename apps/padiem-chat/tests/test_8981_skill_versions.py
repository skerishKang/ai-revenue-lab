"""#8981 PR4: immutable version/restore and evidenced revisions.

Only shared support fixtures; no imports from another test module.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app import account_skill_revision as revision
from app.account_skill_store import AccountSkillStore
from _support.account_skill_fixture_8981 import (
    world, propose, approve, OWNER, OTHER, RUN, REFS, NOW,
)


def _usage(world, skill, *, corrective=False):
    world.conn.execute(
        "INSERT INTO claw_account_skill_usage "
        "(user_id,run_id,skill_id,used_version,corrective_request,created_at) "
        "VALUES (?,?,?,?,?,?)",
        (OWNER, RUN, skill["skill_id"], skill["version"], int(corrective), NOW),
    )


def _approve_edited(world, draft, *, name=None, steps=None):
    body = {
        "name": name or draft["name"], "description": draft["description"],
        "steps": steps or [step["text"] for step in draft["steps"]],
    }
    edited = world.request("PATCH", "/proposals", {
        "proposal_id": draft["proposal_id"], "digest": draft["digest"], "document": body,
    })
    assert edited.status_code == 200, edited.text
    proposal = edited.json()["proposal"]
    response = world.request("POST", "/approve", {
        "proposal_id": proposal["proposal_id"], "digest": proposal["digest"],
        "approved": True,
    })
    assert response.status_code == 200, response.text
    return response.json()["skill"]


def test_versions_list_only_owner_with_dates_and_one_line_change_kinds(world):
    first = approve(world, propose(world, name="Check files"))
    sid = first["skill_id"]
    draft = world.request("POST", "/proposals", {"skill_id": sid}).json()["proposal"]
    second = _approve_edited(world, draft, name="Check folders")
    response = world.request("GET", "/" + sid + "?view=versions")
    assert response.status_code == 200, response.text
    data = response.json()
    assert [r["version"] for r in data["versions"]] == [2, 1]
    assert data["current_version"] == 2
    assert data["versions"][0]["changes"] == ["name"]
    assert data["versions"][1]["changes"] == ["created"]
    assert all(r["approved_at"] for r in data["versions"])
    assert all("steps" not in r for r in data["versions"])
    assert world.request("GET", "/" + sid + "?view=versions", uid=OTHER).status_code == 404
    assert world.request("GET", "/" + sid + "?version=1").json()["skill"] == first
    assert world.request("GET", "/" + sid + "?version=2").json()["skill"] == second


def test_restore_is_only_a_proposal_until_approved_and_appends_a_version(world):
    first = approve(world, propose(world, name="Check files"))
    sid = first["skill_id"]
    second = _approve_edited(
        world, world.request("POST", "/proposals", {"skill_id": sid}).json()["proposal"],
        steps=["Check the corrected folder"],
    )
    restored = world.request("POST", "/proposals", {
        "skill_id": sid, "restore_version": 1,
    })
    assert restored.status_code == 201, restored.text
    candidate = restored.json()["proposal"]
    assert candidate["base_version"] == 2
    assert candidate["name"] == first["name"]
    assert candidate["steps"] == first["steps"]
    assert world.request("GET", "/" + sid).json()["skill"] == second
    assert world.request("GET", "/" + sid + "?view=versions").json()["current_version"] == 2

    third_response = world.request("POST", "/approve", {
        "proposal_id": candidate["proposal_id"], "digest": candidate["digest"],
        "approved": True,
    })
    assert third_response.status_code == 200, third_response.text
    third = third_response.json()["skill"]
    assert third["version"] == 3 and third["previous_version"] == 2
    assert third["steps"] == first["steps"]
    assert world.request("GET", "/" + sid + "?version=1").json()["skill"] == first
    assert world.request("GET", "/" + sid + "?version=2").json()["skill"] == second
    assert [x["version"] for x in world.request("GET", "/" + sid + "?view=versions").json()["versions"]] == [3, 2, 1]
    assert world.request("POST", "/proposals", {
        "skill_id": sid, "restore_version": 1,
    }, uid=OTHER).status_code == 404


def test_stale_restore_fails_cas_and_no_revision_is_rewritten(world):
    initial = approve(world, propose(world))
    sid = initial["skill_id"]
    draft = world.request("POST", "/proposals", {"skill_id": sid}).json()["proposal"]
    _approve_edited(world, draft, name="Edited")
    restore = world.request("POST", "/proposals", {
        "skill_id": sid, "restore_version": 1,
    }).json()["proposal"]
    another = world.request("POST", "/proposals", {"skill_id": sid}).json()["proposal"]
    _approve_edited(world, another, name="Newest")
    attempt = world.request("POST", "/approve", {
        "proposal_id": restore["proposal_id"], "digest": restore["digest"], "approved": True,
    })
    assert attempt.status_code == 409
    assert world.request("GET", "/" + sid).json()["skill"]["version"] == 3


def test_successful_normal_run_never_proposes_revision_without_explicit_correction(world):
    skill = approve(world, propose(world))
    _usage(world, skill, corrective=False)
    body = {"skill_id": skill["skill_id"], "run_id": RUN, "dispatch_ids": REFS}
    result = world.request("POST", "/proposals", body)
    assert result.status_code == 400
    assert result.json()["error"]["code"] == "skill_revision_evidence_required"
    assert world.request("GET", "/" + skill["skill_id"]).json()["skill"]["version"] == 1


def test_corrected_run_requires_receipts_and_an_actual_user_approval(world):
    skill = approve(world, propose(world))
    sid = skill["skill_id"]
    _usage(world, skill, corrective=True)
    body = {"skill_id": sid, "run_id": RUN, "dispatch_ids": REFS}
    draft_response = world.request("POST", "/proposals", body)
    assert draft_response.status_code == 201, draft_response.text
    draft = draft_response.json()["proposal"]
    assert draft["base_version"] == 1
    assert draft["steps"] == skill["steps"]
    assert draft["source_revision_reason"] == "corrected"
    assert world.request("GET", "/" + sid).json()["skill"] == skill
    unchanged = world.request("POST", "/approve", {
        "proposal_id": draft["proposal_id"], "digest": draft["digest"], "approved": True,
    })
    assert unchanged.status_code == 409
    updated = _approve_edited(world, draft, steps=["Review the user's corrected result"])
    assert updated["version"] == 2
    assert updated["steps"][0]["source"] == "user_edit"
    assert world.request("GET", "/" + sid + "?version=1").json()["skill"] == skill
    assert world.request("POST", "/proposals", body).status_code == 404


def test_failed_run_requires_actual_failed_receipt_not_model_claim(world):
    skill = approve(world, propose(world))
    sid = skill["skill_id"]
    _usage(world, skill)
    world.conn.execute("UPDATE claw_run_history SET status='failed' WHERE run_id=?", (RUN,))
    body = {"skill_id": sid, "run_id": RUN, "dispatch_ids": REFS}
    assert world.request("POST", "/proposals", body).status_code == 400
    world.conn.execute(
        "UPDATE oracle_mesh_dispatch SET state='failed',exit_code=1 WHERE dispatch_id=?",
        (REFS[1],),
    )
    candidate = world.request("POST", "/proposals", body)
    assert candidate.status_code == 201, candidate.text
    draft = candidate.json()["proposal"]
    assert draft["source_revision_reason"] == "failed"
    assert draft["steps"] == skill["steps"]
    assert world.request("GET", "/" + sid).json()["skill"]["version"] == 1
    new_version = _approve_edited(world, draft, name="Reviewed after failure")
    assert new_version["version"] == 2
    assert world.request("GET", "/" + sid + "?version=1").json()["skill"] == skill


@pytest.mark.parametrize("tampering", [
    {"dispatch_ids": ["dsp_" + "f" * 32]},
    {"dispatch_ids": [REFS[0], REFS[0]]},
    {"run_id": "run_" + "b" * 24},
])
def test_forged_revision_evidence_is_refused(world, tampering):
    skill = approve(world, propose(world))
    _usage(world, skill, corrective=True)
    data = {"skill_id": skill["skill_id"], "run_id": RUN, "dispatch_ids": REFS}
    data.update(tampering)
    assert world.request("POST", "/proposals", data).status_code in (400, 404)


def test_skill_deletion_removes_all_versions_and_usage(world):
    original = approve(world, propose(world))
    sid = original["skill_id"]
    _usage(world, original)
    draft = world.request("POST", "/proposals", {"skill_id": sid}).json()["proposal"]
    second = _approve_edited(world, draft, name="Later")
    assert second["version"] == 2
    deleted = world.request("DELETE", "/" + sid)
    assert deleted.status_code == 200 and deleted.json()["trashed"] is True
    # Trash keeps versions and usage for restore; the skill disappears from live reads.
    assert world.request("GET", "/" + sid).status_code == 404
    assert world.conn.execute(
        "SELECT count(*) FROM claw_account_skill_usage WHERE user_id=?", (OWNER,),
    ).fetchone()[0] == 1
    assert world.conn.execute(
        "SELECT count(*) FROM claw_account_skill_versions WHERE user_id=?", (OWNER,),
    ).fetchone()[0] == 2
    purged = world.request("DELETE", "/" + sid + "/permanent", {"name": second["name"]})
    assert purged.status_code == 200 and purged.json()["purged"] is True
    assert world.conn.execute(
        "SELECT count(*) FROM claw_account_skill_usage WHERE user_id=?", (OWNER,),
    ).fetchone()[0] == 0
    assert world.conn.execute(
        "SELECT count(*) FROM claw_account_skill_versions WHERE user_id=?", (OWNER,),
    ).fetchone()[0] == 0


def test_direct_user_correction_marks_only_the_real_account_run(world, monkeypatch):
    skill = approve(world, propose(world))
    monkeypatch.setattr(revision, "auth_ready", lambda req: True)
    monkeypatch.setattr(revision, "current_user_id", lambda req: OWNER)
    mock_request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        settings=SimpleNamespace(auth_mode="google"),
        history_store=world.app.state.history_store,
        account_data_db=world.db,
    )))
    asyncio.run(revision.record_used_skill(
        mock_request, {"id": skill["skill_id"], "version": skill["version"]},
        "run_" + "f" * 24, "이름을 고쳐서 다시 실행해 줘",
    ))
    row = world.conn.execute(
        "SELECT corrective_request FROM claw_account_skill_usage "
        "WHERE user_id=? AND run_id=?", (OWNER, "run_" + "f" * 24),
    ).fetchone()
    assert row is not None and row[0] == 1


def test_revision_draft_uses_current_version_cas_against_concurrent_edit(world):
    first = approve(world, propose(world))
    sid = first["skill_id"]
    _usage(world, first, corrective=True)
    revision_candidate = world.request("POST", "/proposals", {
        "skill_id": sid, "run_id": RUN, "dispatch_ids": REFS,
    }).json()["proposal"]
    second = _approve_edited(
        world, world.request("POST", "/proposals", {"skill_id": sid}).json()["proposal"],
        name="Reviewed by another edit",
    )
    stale = world.request("POST", "/approve", {
        "proposal_id": revision_candidate["proposal_id"],
        "digest": revision_candidate["digest"], "approved": True,
    })
    assert stale.status_code == 409
    assert world.request("GET", "/" + sid).json()["skill"] == second
    assert [v["version"] for v in world.request(
        "GET", "/" + sid + "?view=versions",
    ).json()["versions"]] == [2, 1]


def test_account_closure_clears_versions_and_usage_but_not_other_account():
    from _support.account_deletion import (
        DELETER_EMAIL, build_app, call, seed_db, token_for,
    )

    db, accounts = seed_db()
    deleted, other = accounts["deleter"], accounts["other"]
    for uid in (deleted, other):
        assert db.conn.execute(
            "SELECT count(*) FROM claw_account_skill_versions WHERE user_id=?", (uid,),
        ).fetchone()[0] == 1
        assert db.conn.execute(
            "SELECT count(*) FROM claw_account_skill_usage WHERE user_id=?", (uid,),
        ).fetchone()[0] == 1
    app, settings = build_app(db)
    response = call(
        app, settings, "POST", "/api/account/delete",
        token=token_for(settings, deleted),
        body={"confirm": DELETER_EMAIL},
    )
    assert response.status_code == 200, response.text
    for table in ("claw_account_skill_versions", "claw_account_skill_usage"):
        assert db.conn.execute(
            "SELECT count(*) FROM " + table + " WHERE user_id=?", (deleted,),
        ).fetchone()[0] == 0
        assert db.conn.execute(
            "SELECT count(*) FROM " + table + " WHERE user_id=?", (other,),
        ).fetchone()[0] == 1
    db.conn.close()
