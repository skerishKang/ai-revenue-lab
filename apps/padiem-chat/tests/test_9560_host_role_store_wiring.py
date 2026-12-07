"""#9560 follow-up — the CPython host entrypoint wires the role store.

The roles API works only where a caller passes ``platform_admin_role_store``
into ``create_app``. The host entrypoint (``local_cpython.build_app``) never
passed one, so the deployed app kept ``app.state.platform_admin_role_store``
unset and the first real role assignment died inside ``store.assign(...)``
with an AttributeError the route swallowed as 503 with no cause logged.
Nothing about the role-table migration was wrong: on a copy of the production
database the same store assigns VIEW_ONLY, revokes, and leaves audit rows.

These cases run the real host ``build_app`` and pin: the store is wired, a
role assigns and revokes through the live route with audit rows, a database
that stops before the role-table migration takes it and then works the same
way, and a mutation (wiring removed) reproduces exactly the operator's 503.
"""
from __future__ import annotations

import asyncio
import shutil
import sqlite3
from pathlib import Path

import httpx
import pytest

import app.local_cpython as local_cpython
from app.auth import SESSION_COOKIE, create_session_token
from app.history_ids import _user_id

BASE = "https://chat-com2.padiem.net"
OPERATOR_SUBJECT = "host-role-wiring-operator"
MEMBER_SUBJECT = "host-role-wiring-member"
OPERATOR = _user_id(OPERATOR_SUBJECT)
MEMBER = _user_id(MEMBER_SUBJECT)

HOST_ENV = {
    "PADIEM_CHAT_CPYTHON_HOST": "1",
    "PADIEM_CHAT_RUNTIME_MODE": "mock",
    "PADIEM_CHAT_AUTH_MODE": "google",
    "PADIEM_CHAT_WEB_PROVIDER": "off",
    "PADIEM_CHAT_PUBLIC_BASE_URL": BASE,
    "PADIEM_CHAT_SESSION_SECRET": "host-role-wiring-secret-0123456789abcdef",
    "PADIEM_CHAT_GOOGLE_CLIENT_ID": "host-role-wiring.apps.googleusercontent.com",
    "PADIEM_CHAT_GOOGLE_CLIENT_SECRET": "host-role-wiring-secret",
    "PADIEM_CHAT_LOOP_STALL_WATCHDOG": "off",
    "PADIEM_CENTRAL_MODEL_ADMIN_GOOGLE_EMAIL": "operator@example.test",
}


def _host_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    for name in tuple(os.environ):
        if name.startswith(("PADIEM_", "B66_")):
            monkeypatch.delenv(name)
    values = dict(HOST_ENV, PADIEM_CHAT_LOCAL_DATA_DIR=str(tmp_path / "data"))
    for name, value in values.items():
        monkeypatch.setenv(name, value)


def _seed_accounts(db_path: Path) -> None:
    """데이터 파일에 정준 구글 행 두 개를 넣는다(대표·회원)."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    for uid, subject, email in (
        (OPERATOR, OPERATOR_SUBJECT, "operator@example.test"),
        (MEMBER, MEMBER_SUBJECT, "member@example.test"),
    ):
        conn.execute(
            "INSERT INTO users (id, auth_provider, provider_subject, email,"
            " display_name, picture_url, created_at, updated_at)"
            " VALUES (?, 'google', ?, ?, '', '', ?, ?)",
            (uid, subject, email, "2026-12-07T00:00:00Z", "2026-12-07T00:00:00Z"))
    conn.commit()
    conn.close()


def _client(app) -> httpx.AsyncClient:
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE)
    client.cookies.set(
        SESSION_COOKIE,
        create_session_token(app.state.settings, OPERATOR, canonical_session_id=None),
        domain=BASE.removeprefix("https://"),
    )
    return client


def _roles_db_path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "chat.sqlite3"


def test_the_host_entrypoint_wires_the_role_store(tmp_path, monkeypatch):
    _host_env(tmp_path, monkeypatch)
    app = local_cpython.build_app()
    from app.platform_admin_roles import D1PlatformAdminRoleStore

    assert isinstance(app.state.platform_admin_role_store, D1PlatformAdminRoleStore)
    assert app.state.platform_admin_authority is not None


def test_the_host_app_assigns_and_revokes_roles_with_audit_rows(tmp_path, monkeypatch):
    _host_env(tmp_path, monkeypatch)
    app = local_cpython.build_app()
    _seed_accounts(_roles_db_path(tmp_path))

    async def run():
        client = _client(app)
        try:
            assigned = await client.post(
                "/api/admin/roles", json={"user_id": MEMBER, "role": "VIEW_ONLY"},
                headers={"Origin": BASE})
            revoked = await client.delete(f"/api/admin/roles/{MEMBER}")
            again = await client.post(
                "/api/admin/roles", json={"user_id": MEMBER, "role": "ADMIN"},
                headers={"Origin": BASE})
            return assigned, revoked, again
        finally:
            await client.aclose()

    assigned, revoked, again = asyncio.run(run())
    assert assigned.status_code == 200, assigned.json()
    assert assigned.json()["assignment"]["role"] == "VIEW_ONLY"
    assert revoked.status_code == 200, revoked.json()
    assert again.status_code == 200, again.json()

    conn = sqlite3.connect(_roles_db_path(tmp_path))
    conn.row_factory = sqlite3.Row
    roles = conn.execute(
        "SELECT role FROM platform_admin_roles WHERE user_id=?", (MEMBER,)).fetchall()
    assert [row["role"] for row in roles] == ["ADMIN"]
    audit = conn.execute(
        "SELECT current_role FROM platform_admin_role_audit"
        " WHERE target_user_id=? ORDER BY id", (MEMBER,)).fetchall()
    assert [row["current_role"] for row in audit] == ["VIEW_ONLY", None, "ADMIN"]
    conn.close()


def test_a_database_that_stops_before_the_role_migration_takes_it_and_assigns(
        tmp_path, monkeypatch):
    """운영이 겪은 순서 그대로: 역할 표 이전까지 적용한 뒤 그 하나를 적용한다."""
    _host_env(tmp_path, monkeypatch)
    source = local_cpython.MIGRATIONS_DIR
    staged = tmp_path / "migrations-before-160"
    staged.mkdir()
    for path in sorted(source.glob("*.sql")):
        if path.name.startswith("160_"):
            continue
        shutil.copy(path, staged / path.name)

    db_path = tmp_path / "before-160.sqlite3"
    conn = sqlite3.connect(db_path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    assert local_cpython.apply_migrations(conn, migrations_dir=staged) > 100
    before = conn.execute("SELECT COUNT(*) FROM platform_admin_roles").fetchone()[0]
    conn.executescript((source / "160_view_only_admin_role.sql").read_text(encoding="utf-8"))
    after = conn.execute("SELECT COUNT(*) FROM platform_admin_roles").fetchone()[0]
    assert before == after == 0
    for uid, subject, email in (
            (OPERATOR, OPERATOR_SUBJECT, "operator@example.test"),
            (MEMBER, MEMBER_SUBJECT, "member@example.test")):
        conn.execute(
            "INSERT INTO users (id, auth_provider, provider_subject, email,"
            " display_name, picture_url, created_at, updated_at)"
            " VALUES (?, 'google', ?, ?, '', '', '2026-12-07T00:00:00Z', '2026-12-07T00:00:00Z')",
            (uid, subject, email))

    from app.d1_sqlite import SqliteD1
    from app.platform_admin_roles import D1PlatformAdminRoleStore

    store = D1PlatformAdminRoleStore(SqliteD1(conn))
    for role in ("VIEW_ONLY", "ADMIN"):
        assignment = asyncio.run(store.assign(
            actor_user_id=OPERATOR, target_user_id=MEMBER, role=role))
        assert assignment.role == role
        revocation = asyncio.run(store.revoke(
            actor_user_id=OPERATOR, target_user_id=MEMBER))
        assert revocation.revoked is True
    audit = conn.execute(
        "SELECT current_role FROM platform_admin_role_audit"
        " WHERE target_user_id=? ORDER BY id", (MEMBER,)).fetchall()
    assert [row["current_role"] for row in audit] == ["VIEW_ONLY", None, "ADMIN", None]
    conn.close()


def test_without_the_wiring_the_assign_is_the_operators_503(tmp_path, monkeypatch, capsys):
    """변이 시험: 연결을 빼면 운영이 본 503이 그대로 재현된다."""
    _host_env(tmp_path, monkeypatch)
    monkeypatch.setattr(local_cpython, "D1PlatformAdminRoleStore", lambda db: None)
    app = local_cpython.build_app()
    _seed_accounts(_roles_db_path(tmp_path))

    async def run():
        client = _client(app)
        try:
            return await client.post(
                "/api/admin/roles", json={"user_id": MEMBER, "role": "VIEW_ONLY"},
                headers={"Origin": BASE})
        finally:
            await client.aclose()

    response = asyncio.run(run())
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "admin_role_store_unavailable"
    # 원인이 이제 저널에 남는다(예외 종류, 값 없이).
    assert "admin_role_store_failure cause=AttributeError" in capsys.readouterr().out
