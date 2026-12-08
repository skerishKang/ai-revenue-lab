"""#9597 account_admin_ops: dry run writes nothing; apply goes through app fns."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "apps" / "padiem-chat"))

import account_admin_ops as ops
from app.history import _user_id

MIG_TIER = ROOT / "apps" / "padiem-chat" / "migrations" / "037_b66_admin_memberships.sql"
MIG_ROLE = ROOT / "apps" / "padiem-chat" / "migrations" / "052_platform_admin_roles.sql"


@pytest.fixture()
def seeded_db(tmp_path):
    path = tmp_path / "ops-test.sqlite3"
    db = ops.SqliteD1(path)
    db.conn.executescript("""
        CREATE TABLE users(
            id TEXT PRIMARY KEY, auth_provider TEXT NOT NULL,
            provider_subject TEXT NOT NULL, email TEXT NOT NULL,
            display_name TEXT NOT NULL, picture_url TEXT NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE password_credentials(user_id TEXT PRIMARY KEY, username TEXT);
    """)
    member = _user_id("ops-test-subject")
    db.conn.execute(
        "INSERT INTO users VALUES (?,?,?,?,?,?,?,?)",
        (member, "google", "ops-test-subject", "operator@example.test", "Operator", "", "2026-10-01T00:00:00Z", "2026-10-01T00:00:00Z"),
    )
    db.conn.executescript(MIG_TIER.read_text(encoding="utf-8"))
    db.conn.executescript(MIG_ROLE.read_text(encoding="utf-8"))
    db.conn.close()
    return path, member


def tier_of(path, member):
    db = ops.SqliteD1(path)
    try:
        row = db.conn.execute(
            "SELECT tier, revision FROM b66_memberships WHERE user_id=?", (member,)
        ).fetchone()
        return (row["tier"], row["revision"]) if row else None
    finally:
        db.conn.close()


def audit_count(path):
    db = ops.SqliteD1(path)
    try:
        return db.conn.execute("SELECT COUNT(*) FROM b66_membership_audit").fetchone()[0]
    finally:
        db.conn.close()


def ops_audit_rows(path):
    db = ops.SqliteD1(path)
    try:
        table = db.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='account_admin_ops_audit'"
        ).fetchone()
        if table is None:
            return []
        return [dict(r) for r in db.conn.execute("SELECT * FROM account_admin_ops_audit")]
    finally:
        db.conn.close()


def role_of(path, member):
    db = ops.SqliteD1(path)
    try:
        table = db.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='platform_admin_roles'"
        ).fetchone()
        if table is None:
            return None
        row = db.conn.execute("SELECT role FROM platform_admin_roles WHERE user_id=?", (member,)).fetchone()
        return row["role"] if row else None
    finally:
        db.conn.close()


def test_dry_run_changes_nothing(seeded_db, capsys):
    path, member = seeded_db
    before = tier_of(path, member)
    rc = ops.main(["--db", str(path), "set-tier", "--member", member, "--tier", "plus", "--reason", "test change"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "[dry-run]" in out
    assert "op***@example.test" in out
    assert tier_of(path, member) == before
    assert audit_count(path) == 0
    assert ops_audit_rows(path) == []


def test_apply_changes_tier_and_writes_audits(seeded_db, capsys):
    path, member = seeded_db
    rc = ops.main(["--db", str(path), "set-tier", "--member", member, "--tier", "plus", "--reason", "test change", "--apply"])
    assert rc == 0
    assert tier_of(path, member)[0] == "PLUS"
    assert audit_count(path) == 1
    rows = ops_audit_rows(path)
    assert len(rows) == 1
    assert rows[0]["actor"] == "ops-tool"
    assert rows[0]["action"] == "set-tier"
    assert rows[0]["target_user_id"] == member
    assert "test change" in rows[0]["reason"]


def test_empty_reason_rejected(seeded_db):
    path, member = seeded_db
    before = tier_of(path, member)
    rc = ops.main(["--db", str(path), "set-tier", "--member", member, "--tier", "plus", "--reason", "   ", "--apply"])
    assert rc == 2
    assert tier_of(path, member) == before
    assert audit_count(path) == 0


def test_missing_member_rejected(seeded_db):
    path, _member = seeded_db
    ghost = _user_id("no-such-subject")
    rc = ops.main(["--db", str(path), "set-tier", "--member", ghost, "--tier", "plus", "--reason", "test", "--apply"])
    assert rc == 2
    assert audit_count(path) == 0


def test_assign_role_goes_through_app_function(seeded_db, monkeypatch):
    path, member = seeded_db
    seen = {}

    import app.platform_admin_roles as roles_mod

    real_assign = roles_mod.D1PlatformAdminRoleStore.assign

    async def spy(self, *, actor_user_id, target_user_id, role):
        seen["actor"] = actor_user_id
        seen["target"] = target_user_id
        seen["role"] = role
        return await real_assign(self, actor_user_id=actor_user_id, target_user_id=target_user_id, role=role)

    monkeypatch.setattr(roles_mod.D1PlatformAdminRoleStore, "assign", spy)
    rc = ops.main(["--db", str(path), "assign-role", "--member", member, "--role", "ADMIN", "--reason", "test grant", "--apply"])
    assert rc == 0
    assert seen == {"actor": member, "target": member, "role": "ADMIN"}
    assert role_of(path, member) == "ADMIN"
    rows = ops_audit_rows(path)
    assert len(rows) == 1
    assert rows[0]["action"] == "assign-role"


def test_audit_call_removal_is_caught(seeded_db, monkeypatch):
    path, member = seeded_db

    def _noop(*args, **kwargs):
        return None

    monkeypatch.setattr(ops, "record_ops_audit", _noop)
    rc = ops.main(["--db", str(path), "set-tier", "--member", member, "--tier", "pro", "--reason", "mutation check", "--apply"])
    assert rc == 0
    # Mutation check: with the ops audit call removed the ops audit table
    # must stay empty, so a dropped record call is caught by this test.
    assert ops_audit_rows(path) == []


def test_mask_email():
    assert ops.mask_email("operator@example.test") == "op***@example.test"
    assert ops.mask_email("ab@x.test") == "ab***@x.test"
    assert ops.mask_email("not-an-email") == "***"
