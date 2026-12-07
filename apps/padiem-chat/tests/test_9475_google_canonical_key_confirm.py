"""#9475 후속 — 구글 정준 행은 이메일 확정 RPC를 요구하지 않는다.

#9475의 확정 계약은 비밀번호 자격 시대(credential_epoch·지문)를 묶는다. 구글
정준 행(주제 해시가 곧 id)은 로그인 때 이미 이메일이 확인됐으므로 그 계약을
요구할 수 없고, 요구하면 발급이 구조적으로 막힌다(운영에서 디자인 계정 키
발급이 전부 롤백된 원인). 이메일 가입(비밀번호) 행과 공용 로그인(shared:) 행은
지금처럼 확인을 요구한다 — 비밀값이 없으면 지금과 같이 실패·즉시 폐기다.

세 가지를 고정한다: 구글 정준 행은 확정 없이 발급이 성공하고, 이메일 가입 행은
지금처럼 실패하며, 판정을 빼면(변이) 구글 정준 행도 실패한다.
"""
from __future__ import annotations

import asyncio
import hashlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import persona_key_issue as tool  # noqa: E402
from app.d1_sqlite import SqliteD1  # noqa: E402
from app.history_ids import _password_user_id, _user_id  # noqa: E402
from app.ops_audit_store import OpsAuditStore  # noqa: E402
from app.persona_key_store import PersonaKeyStore  # noqa: E402
from _support.ops_audit_helpers import database  # noqa: E402


def _canonical_google_id(subject: str) -> str:
    return _user_id(subject)


def _seed_account(db, *, uid: str, subject: str, provider_subject: str | None = None) -> None:
    db.execute(
        "INSERT INTO users (id,auth_provider,provider_subject,email,display_name,"
        "picture_url,created_at,updated_at,ai_tester)"
        " VALUES (?,'google',?,'x@example.test','','','','2026-12-07T00:00:00Z',1)",
        (uid, provider_subject or subject))


def _stores(*rows):
    db, _ = database(full=True)
    for row in rows:
        _seed_account(db, **row)
    adapter = SqliteD1(db)
    return db, PersonaKeyStore(adapter), OpsAuditStore(adapter)


def _no_auth_state():
    """비밀값도 전송 통로도 없는 상태 — 확인 RPC는 반드시 실패해야 하는 환경."""
    return None


def test_a_canonical_google_account_needs_no_confirmation_rpc(tmp_path):
    subject = "google-canonical-" + "a" * 8
    uid = _canonical_google_id(subject)
    db, store, audit = _stores({"uid": uid, "subject": subject})
    repo = tmp_path / "repo"
    repo.mkdir()
    out = tmp_path / "keys" / "google.key"
    out.parent.mkdir()
    lines = asyncio.run(tool.run_issue(
        store, audit, account=uid, out=str(out), apply=True,
        auth_state=_no_auth_state(), repo_root=repo))
    assert out.read_text(encoding="ascii").strip().startswith("pak_")
    assert "email_confirmation_updated=not_required" in lines
    assert _run_key(store, out) is not None
    assert db.execute(
        "SELECT COUNT(*) FROM persona_keys WHERE user_id=?", (uid,)).fetchone()[0] == 1


def _run_key(store, out):
    return asyncio.run(store.find_live_by_key(out.read_text(encoding="ascii").strip()))


def test_a_password_account_still_requires_the_confirmation(tmp_path):
    username = "persona-mailer"
    uid = _password_user_id(username)
    db, store, audit = _stores({"uid": uid, "subject": username,
                                "provider_subject": "password:" + username})
    db.execute(
        "INSERT INTO password_credentials (user_id, username, password_hash, created_at, updated_at)"
        " VALUES (?, ?, '', '2026-12-07T00:00:00Z', '2026-12-07T00:00:00Z')", (uid, username))
    repo = tmp_path / "repo"
    repo.mkdir()
    out = tmp_path / "keys" / "mail.key"
    out.parent.mkdir()
    with pytest.raises(tool.ToolError) as exc:
        asyncio.run(tool.run_issue(
            store, audit, account=uid, out=str(out), apply=True,
            auth_state=_no_auth_state(), repo_root=repo))
    assert exc.value.code == "PERSONA_EMAIL_CONFIRMATION_FAILED"
    # fail closed: no file, no live key.
    assert not out.exists()
    assert db.execute(
        "SELECT COUNT(*) FROM persona_keys WHERE user_id=? AND revoked_at IS NULL",
        (uid,)).fetchone()[0] == 0


def test_a_shared_login_row_still_requires_the_confirmation(tmp_path):
    uid = _user_id("shared-subject-marker")
    db, store, audit = _stores({"uid": uid, "subject": "shared:sub_sharedmarker"})
    repo = tmp_path / "repo"
    repo.mkdir()
    out = tmp_path / "keys" / "shared.key"
    out.parent.mkdir()
    with pytest.raises(tool.ToolError) as exc:
        asyncio.run(tool.run_issue(
            store, audit, account=uid, out=str(out), apply=True,
            auth_state=_no_auth_state(), repo_root=repo))
    assert exc.value.code == "PERSONA_EMAIL_CONFIRMATION_FAILED"
    assert not out.exists()


def test_the_mutation_removing_the_judgment_fails_the_google_case(tmp_path, monkeypatch):
    """변이 시험: 판정을 빼면 구글 정준 행도 지금처럼 실패한다."""
    async def always_false(self, user_id):
        return False

    monkeypatch.setattr(PersonaKeyStore, "is_canonical_google_account", always_false)
    subject = "google-canonical-" + "b" * 8
    uid = _canonical_google_id(subject)
    db, store, audit = _stores({"uid": uid, "subject": subject})
    repo = tmp_path / "repo"
    repo.mkdir()
    out = tmp_path / "keys" / "google.key"
    out.parent.mkdir()
    with pytest.raises(tool.ToolError) as exc:
        asyncio.run(tool.run_issue(
            store, audit, account=uid, out=str(out), apply=True,
            auth_state=_no_auth_state(), repo_root=repo))
    assert exc.value.code == "PERSONA_EMAIL_CONFIRMATION_FAILED"
    assert not out.exists()
