import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import ai_customer_mark as tool  # noqa: E402
from app.d1_sqlite import SqliteD1  # noqa: E402
from app.ops_audit_store import OpsAuditStore  # noqa: E402
from app.persona_key_store import PersonaKeyError, PersonaKeyStore, issue_persona_key, mark_ai_customer  # noqa: E402
from _support.ops_audit_helpers import OWNER, database  # noqa: E402

ACCOUNT = "usr_" + "d" * 32


def run(coro):
    return asyncio.run(coro)


def stores(*, marked=0):
    db, _ = database(full=True)
    db.execute(
        "INSERT INTO users (id,auth_provider,provider_subject,email,display_name,picture_url,"
        "created_at,updated_at,ai_tester) VALUES (?,'google',?,'private@example.test','Private Name','','','',?)",
        (ACCOUNT, ACCOUNT, marked))
    adapter = SqliteD1(db)
    return db, PersonaKeyStore(adapter), OpsAuditStore(adapter)


class AdminAuthority:
    def __init__(self, accounts=()):
        self.accounts = set(accounts)

    async def is_global_model_admin(self, *, user_id):
        return user_id in self.accounts


def test_mark_account_and_issue_persona_key_afterward():
    db, store, audit = stores()
    status = run(mark_ai_customer(store, audit, account_id=ACCOUNT, actor="ops-tool",
                                  admin_authority=AdminAuthority()))
    assert status == "marked"
    assert run(store.is_ai_customer(ACCOUNT))
    row, key = run(issue_persona_key(store, audit, account_id=ACCOUNT, actor="ops-tool"))
    assert row["account_id"] == ACCOUNT and key.startswith("pak_")
    assert db.execute("SELECT COUNT(*) FROM ops_audit_log WHERE action='ai_customer_mark'").fetchone()[0] == 1


def test_missing_and_admin_are_rejected():
    db, store, audit = stores()
    with pytest.raises(PersonaKeyError, match="ai_customer_account_not_found"):
        run(mark_ai_customer(store, audit, account_id="usr_" + "e" * 32, actor="ops-tool"))
    with pytest.raises(PersonaKeyError, match="ai_customer_admin_refused"):
        run(mark_ai_customer(store, audit, account_id=ACCOUNT, actor="ops-tool",
                             admin_authority=AdminAuthority([ACCOUNT])))
    assert db.execute("SELECT COUNT(*) FROM ops_audit_log WHERE action='ai_customer_mark'").fetchone()[0] == 0


def test_already_marked_is_untouched_without_audit():
    db, store, audit = stores(marked=1)
    before = db.execute("SELECT updated_at FROM users WHERE id=?", (ACCOUNT,)).fetchone()[0]
    assert run(mark_ai_customer(store, audit, account_id=ACCOUNT, actor="ops-tool")) == "already_marked"
    assert db.execute("SELECT updated_at FROM users WHERE id=?", (ACCOUNT,)).fetchone()[0] == before
    assert db.execute("SELECT COUNT(*) FROM ops_audit_log WHERE action='ai_customer_mark'").fetchone()[0] == 0


def test_preview_does_not_write_and_discloses_no_profile_fields():
    db, store, audit = stores()
    before = db.execute("SELECT ai_tester FROM users WHERE id=?", (ACCOUNT,)).fetchone()[0]
    lines = run(tool.run_mark(store, audit, account=ACCOUNT, admin_authority=AdminAuthority()))
    assert lines == [f"account={ACCOUNT}", "status=will_mark", "admin=false", "ok=true"]
    assert "Private Name" not in " ".join(lines) and "private@example.test" not in " ".join(lines)
    assert db.execute("SELECT ai_tester FROM users WHERE id=?", (ACCOUNT,)).fetchone()[0] == before
    assert db.execute("SELECT COUNT(*) FROM ops_audit_log WHERE action='ai_customer_mark'").fetchone()[0] == 0


def test_mark_creates_exactly_one_audit_row():
    db, store, audit = stores()
    run(mark_ai_customer(store, audit, account_id=ACCOUNT, actor="ops-tool"))
    run(mark_ai_customer(store, audit, account_id=ACCOUNT, actor="ops-tool"))
    rows = db.execute("SELECT action,target_id FROM ops_audit_log WHERE action='ai_customer_mark'").fetchall()
    assert len(rows) == 1 and rows[0]["target_id"] == ACCOUNT
