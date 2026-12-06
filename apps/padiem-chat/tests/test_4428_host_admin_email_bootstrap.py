"""#4428 follow-up — the host entrypoint resolves BOTH operator email settings.

The Worker entrypoint applies one trusted operator bootstrap
(resolve_super_admin_bootstrap) for B66 and Central. The host entrypoint
(local_cpython.build_app) read only the central setting directly, so a
deployment configured with only the central legacy binding answered
/api/b66/admin/me with admin:false for the real operator forever.

These cases run the real host build_app with environment combinations and
check the admin email each product store actually receives, then the
/api/b66/admin/me gate itself against the seeded identity table (a Google
operator, the same email carrying a password credential, and another user).
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import httpx
import pytest

import app.local_cpython as local_cpython
from app.auth import create_session_token
from app.config import Settings
from app.b66_admin_routes import b66_admin_me
from app.b66_member_admin import D1B66MemberAdminStore

OPERATOR = "owner@example.test"
SEEDED_OPERATOR = "admin@example.test"
OTHER = "central@example.test"
B66_ONLY = "b66@example.test"


# --- a minimal SQLite D1 and the identity rows the admin gate judges ------
# (kept inline: the structure ratchet forbids new test-to-test import edges)

class _Statement:
    def __init__(self, db, sql, args=()):
        self.db, self.sql, self.args = db, sql, args

    def bind(self, *args):
        return _Statement(self.db, self.sql, args)

    async def first(self):
        row = self.db.conn.execute(self.sql, self.args).fetchone()
        return dict(row) if row else None

    async def run(self):
        from types import SimpleNamespace

        cursor = self.db.conn.execute(self.sql, self.args)
        return SimpleNamespace(
            results=[dict(row) for row in cursor.fetchall()],
            meta={"changes": cursor.rowcount},
        )


class _SqliteD1:
    def __init__(self):
        import sqlite3

        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row

    def prepare(self, sql):
        return _Statement(self, sql)

    async def batch(self, statements):
        with self.conn:
            return [await stmt.run() for stmt in statements]


def _seed_admin_gate_db():
    from app.history import _password_user_id, _user_id

    ROOT = Path(__file__).resolve().parents[1]
    migration = ROOT / "migrations" / "037_b66_admin_memberships.sql"
    db = _SqliteD1()
    db.conn.executescript("""
        CREATE TABLE users(
            id TEXT PRIMARY KEY, auth_provider TEXT NOT NULL,
            provider_subject TEXT NOT NULL,email TEXT NOT NULL,
            display_name TEXT NOT NULL,picture_url TEXT NOT NULL,
            created_at TEXT NOT NULL,updated_at TEXT NOT NULL
        );
        CREATE TABLE password_credentials(user_id TEXT PRIMARY KEY, username TEXT);
    """)
    admin = _user_id("google-subject-real")
    legacy = _user_id("google-subject-cgi")
    fake = _password_user_id("fake-admin")
    for uid, subj, email in [
        (admin, "google-subject-real", SEEDED_OPERATOR),
        (legacy, "google-subject-cgi", "cgi1003@cgi1003.test"),
        (fake, "password:fake-admin", SEEDED_OPERATOR),
    ]:
        db.conn.execute(
            "INSERT INTO users VALUES (?,?,?,?,?,?,?,?)",
            (uid, "google", subj, email, "QA user", "",
             "2026-10-01T00:00:00Z", "2026-10-01T00:00:00Z"),
        )
    db.conn.execute("INSERT INTO password_credentials VALUES (?,?)", (fake, "fake-admin"))
    db.conn.executescript(migration.read_text(encoding="utf-8"))
    return db, admin, legacy, fake

HOST_ENV = {
    "PADIEM_CHAT_CPYTHON_HOST": "1",
    "PADIEM_CHAT_RUNTIME_MODE": "mock",
    "PADIEM_CHAT_AUTH_MODE": "off",
    "PADIEM_CHAT_WEB_PROVIDER": "off",
    "PADIEM_CHAT_PUBLIC_BASE_URL": "https://chat-com2.padiem.net",
    "PADIEM_CHAT_SESSION_SECRET": "test-local-secret-0123456789abcdef",
    "PADIEM_CHAT_LOOP_STALL_WATCHDOG": "off",
}


def _host_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: dict) -> None:
    for name in tuple(os.environ):
        if name.startswith(("PADIEM_", "B66_")):
            monkeypatch.delenv(name)
    values = dict(HOST_ENV, PADIEM_CHAT_LOCAL_DATA_DIR=str(tmp_path / "data"))
    values.update(extra)
    for name, value in values.items():
        monkeypatch.setenv(name, value)


def _admin_emails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: dict) -> tuple[str, str]:
    _host_env(tmp_path, monkeypatch, extra)
    app = local_cpython.build_app()
    store = app.state.b66_member_admin_store
    return store.admin_email, app.state.central_admin_google_email


def test_a_shared_binding_wires_both_products(tmp_path, monkeypatch):
    assert _admin_emails(tmp_path, monkeypatch, {
        "PADIEM_SUPER_ADMIN_GOOGLE_EMAIL": OPERATOR,
    }) == (OPERATOR, OPERATOR)


def test_a_legacy_b66_binding_alone_still_configures_b66(tmp_path, monkeypatch):
    assert _admin_emails(tmp_path, monkeypatch, {
        "B66_ADMIN_GOOGLE_EMAIL": B66_ONLY,
    }) == (B66_ONLY, "")


def test_the_current_central_only_deployment_keeps_b66_unconfigured(tmp_path, monkeypatch):
    # What production runs today: only the central legacy binding. The rule
    # keeps legacy compatibility, so B66 stays empty until the shared binding
    # (or the B66 legacy binding) is provisioned on the host.
    assert _admin_emails(tmp_path, monkeypatch, {
        "PADIEM_CENTRAL_MODEL_ADMIN_GOOGLE_EMAIL": OTHER,
    }) == ("", OTHER)


def test_a_shared_binding_agreeing_with_legacies_wins_for_both(tmp_path, monkeypatch):
    assert _admin_emails(tmp_path, monkeypatch, {
        "PADIEM_SUPER_ADMIN_GOOGLE_EMAIL": OPERATOR,
        "B66_ADMIN_GOOGLE_EMAIL": OPERATOR,
        "PADIEM_CENTRAL_MODEL_ADMIN_GOOGLE_EMAIL": OPERATOR,
    }) == (OPERATOR, OPERATOR)


def test_a_conflicting_legacy_binding_fails_both_closed(tmp_path, monkeypatch):
    assert _admin_emails(tmp_path, monkeypatch, {
        "PADIEM_SUPER_ADMIN_GOOGLE_EMAIL": OPERATOR,
        "PADIEM_CENTRAL_MODEL_ADMIN_GOOGLE_EMAIL": OTHER,
    }) == ("", "")


def test_an_invalid_shared_binding_fails_both_closed(tmp_path, monkeypatch):
    assert _admin_emails(tmp_path, monkeypatch, {
        "PADIEM_SUPER_ADMIN_GOOGLE_EMAIL": "not-an-email",
        "PADIEM_CENTRAL_MODEL_ADMIN_GOOGLE_EMAIL": OTHER,
    }) == ("", "")


def test_an_invalid_legacy_value_normalizes_to_unconfigured(tmp_path, monkeypatch):
    assert _admin_emails(tmp_path, monkeypatch, {
        "B66_ADMIN_GOOGLE_EMAIL": "not-an-email",
    }) == ("", "")


def test_an_empty_but_present_legacy_value_is_unconfigured(tmp_path, monkeypatch):
    assert _admin_emails(tmp_path, monkeypatch, {
        "B66_ADMIN_GOOGLE_EMAIL": "",
    }) == ("", "")


def _admin_gate_app(db, b66_email: str):
    from starlette.applications import Starlette
    from starlette.routing import Route

    settings = Settings(auth_mode="hybrid", session_secret="x" * 48)
    app = Starlette(routes=[Route("/api/b66/admin/me", b66_admin_me, methods=["GET"])])
    app.state.settings = settings
    app.state.history_store = object()
    app.state.b66_member_admin_store = D1B66MemberAdminStore(db, admin_email=b66_email)
    return app, settings


def test_the_admin_gate_admits_only_the_google_operator_account(monkeypatch):
    """The wiring the host now produces keeps every identity rule intact.

    admin:true requires the Google provider subject derived user_id with no
    password credential; the same email behind a password account and any
    other account stay admin:false. The store's admin email comes from the
    host resolver exactly as the fixed deployment path feeds it (the shared
    binding alone, which is what the operator must provision on the host).
    """
    for name in tuple(os.environ):
        if name.startswith(("PADIEM_", "B66_")):
            monkeypatch.delenv(name)
    # The seeded operator identity carries this email; the bootstrap wires it.
    monkeypatch.setenv("PADIEM_SUPER_ADMIN_GOOGLE_EMAIL", SEEDED_OPERATOR)
    db, admin, legacy, password_impostor = _seed_admin_gate_db()
    resolved = asyncio.run(_resolved_b66_email())
    assert resolved == SEEDED_OPERATOR
    app, settings = _admin_gate_app(db, resolved)

    def token(uid):
        return {"padiem_session": create_session_token(
            settings, uid, canonical_session_id="session_test_a")}

    async def call(uid):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="https://chat.padiem.net",
        ) as client:
            return (await client.get("/api/b66/admin/me", cookies=token(uid))).json()

    assert asyncio.run(call(admin)) == {"ok": True, "admin": True}
    assert asyncio.run(call(password_impostor)) == {"ok": True, "admin": False}
    assert asyncio.run(call(legacy)) == {"ok": True, "admin": False}


async def _resolved_b66_email() -> str:
    """Run the host resolver the way the fixed entrypoint does and take B66."""
    from app.padiem_super_admin_bootstrap import resolve_super_admin_bootstrap

    b66, _ = resolve_super_admin_bootstrap(
        shared=os.getenv("PADIEM_SUPER_ADMIN_GOOGLE_EMAIL"),
        legacy_b66=os.getenv("B66_ADMIN_GOOGLE_EMAIL"),
        legacy_central=os.getenv("PADIEM_CENTRAL_MODEL_ADMIN_GOOGLE_EMAIL"),
    )
    return b66
