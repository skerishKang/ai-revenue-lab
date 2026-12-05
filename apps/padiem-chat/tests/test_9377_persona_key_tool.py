"""#9377 운영 도구: 키는 화면에 찍지 않고 지정한 파일에만 쓴다(저장소 밖, 고객마다 하나, 권한 600)."""
import asyncio
import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import persona_key_issue as tool  # noqa: E402
from app.d1_sqlite import SqliteD1  # noqa: E402
from app.ops_audit_store import OpsAuditStore  # noqa: E402
from app.persona_key_store import KEY_RE, PersonaKeyStore  # noqa: E402
from _support.ops_audit_helpers import OWNER, database  # noqa: E402

AI = "usr_" + "c" * 32


def _stores():
    db, _ = database(full=True)
    db.execute(
        "INSERT INTO users (id,auth_provider,provider_subject,email,display_name,picture_url,"
        "created_at,updated_at,ai_tester) VALUES (?,'google',?,'x@example.test','','','','',1)",
        (AI, AI))
    adapter = SqliteD1(db)
    return db, PersonaKeyStore(adapter), OpsAuditStore(adapter)


def _run(coro):
    return asyncio.run(coro)


def _auth(*, status=200, updated=1):
    async def transport(**_kwargs):
        return SimpleNamespace(status_code=status,
                               json=lambda: {'ok': True, 'updated': updated} if status == 200 else {})
    return SimpleNamespace(
        settings=SimpleNamespace(password_rpc_secret='synthetic-rpc-secret-32chars-minimum',
                                 auth_admin_secret='synthetic-admin-secret-32chars-minimum'),
        persona_email_confirmation_transport=transport)


def test_apply_writes_the_key_only_to_the_named_file(tmp_path, capsys):
    db, store, audit = _stores()
    repo = tmp_path / "repo"
    repo.mkdir()
    out = tmp_path / "keys" / "one.key"
    out.parent.mkdir()
    lines = _run(tool.run_issue(store, audit, account=AI, out=str(out), apply=True,
                                auth_state=_auth(), repo_root=repo))
    key = out.read_text(encoding="ascii").strip()
    assert KEY_RE.fullmatch(key)
    assert all(key not in line and key[4:] not in line for line in lines)
    if os.name != "nt":
        assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert _run(store.find_live_by_key(key)) is not None
    id_file = out.with_name("one.key.id")      # 브라우저 로그인 도구가 같은 키인지 알아보는 표식
    key_id = db.execute("SELECT id FROM persona_keys").fetchone()[0]
    assert id_file.read_text(encoding="ascii").strip() == key_id and key not in id_file.read_text()
    if os.name != "nt":
        assert stat.S_IMODE(id_file.stat().st_mode) == 0o600
    action = db.execute("SELECT actor_user_id FROM ops_audit_log WHERE action='persona_key_issue'").fetchone()
    assert action[0] == "ops-tool"
    # one file per customer: a second run never overwrites it.
    with pytest.raises(tool.ToolError) as exc:
        _run(tool.run_issue(store, audit, account=AI, out=str(out), apply=True, repo_root=repo))
    assert exc.value.code == "OUT_EXISTS"
    assert out.read_text(encoding="ascii").strip() == key
    assert db.execute("SELECT COUNT(*) FROM persona_keys").fetchone()[0] == 1
    assert key not in capsys.readouterr().out


def test_reissue_reports_an_idempotent_auth_update_and_keeps_both_keys_live(tmp_path):
    db, store, audit = _stores()
    first, second = tmp_path / 'first.key', tmp_path / 'second.key'
    one = _run(tool.run_issue(store, audit, account=AI, out=str(first), apply=True,
                              auth_state=_auth(updated=1), repo_root=tmp_path / 'repo'))
    two = _run(tool.run_issue(store, audit, account=AI, out=str(second), apply=True,
                              auth_state=_auth(updated=0), repo_root=tmp_path / 'repo'))
    assert one[-2:] == ['email_confirmation_updated=1', 'ok=true']
    assert two[-2:] == ['email_confirmation_updated=0', 'ok=true']
    assert db.execute('SELECT COUNT(*) FROM persona_keys WHERE revoked_at IS NULL').fetchone()[0] == 2
    assert _run(store.find_live_by_key(first.read_text().strip())) is not None
    assert _run(store.find_live_by_key(second.read_text().strip())) is not None


@pytest.mark.parametrize('status', [401, 403, 503])
def test_auth_failure_revokes_the_new_key_and_writes_no_file(tmp_path, status):
    db, store, audit = _stores()
    out = tmp_path / 'refused.key'
    with pytest.raises(tool.ToolError) as exc:
        _run(tool.run_issue(store, audit, account=AI, out=str(out), apply=True,
                            auth_state=_auth(status=status), repo_root=tmp_path / 'repo'))
    assert exc.value.code == 'PERSONA_EMAIL_CONFIRMATION_FAILED'
    assert not out.exists() and not out.with_name(out.name + '.id').exists()
    assert db.execute('SELECT COUNT(*) FROM persona_keys WHERE revoked_at IS NULL').fetchone()[0] == 0
    assert db.execute('SELECT COUNT(*) FROM persona_keys WHERE revoked_at IS NOT NULL').fetchone()[0] == 1


def test_preview_writes_nothing_and_inside_repo_is_refused(tmp_path):
    db, store, audit = _stores()
    repo = tmp_path / "repo"
    repo.mkdir()
    out = tmp_path / "two.key"
    lines = _run(tool.run_issue(None, None, account=AI, out=str(out), repo_root=repo))
    assert lines[-1] == "ok=true" and not out.exists()
    with pytest.raises(tool.ToolError) as exc:
        _run(tool.run_issue(store, audit, account=AI, out=str(repo / "x.key"), apply=True, repo_root=repo))
    assert exc.value.code == "OUT_INSIDE_REPO"
    assert db.execute("SELECT COUNT(*) FROM persona_keys").fetchone()[0] == 0


def test_non_ai_customer_gets_no_key_and_no_file(tmp_path):
    db, store, audit = _stores()
    out = tmp_path / "three.key"
    with pytest.raises(tool.ToolError) as exc:
        _run(tool.run_issue(store, audit, account=OWNER, out=str(out), apply=True,
                            repo_root=tmp_path / "repo"))
    assert exc.value.code == "PERSONA_KEY_ACCOUNT_NOT_AI_CUSTOMER"
    assert not out.exists()
    with pytest.raises(tool.ToolError):
        _run(tool.run_issue(store, audit, account="nope", out=str(out), apply=True,
                            repo_root=tmp_path / "repo"))
