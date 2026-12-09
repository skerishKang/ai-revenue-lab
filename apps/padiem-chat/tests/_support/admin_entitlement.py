"""공용 관리자 권한 시험 하니스 (#5483에서 분리).

SQLite D1 대역, 회원 시드, 앱 조립, 역할 부여, 세션 쿠키와 클라이언트를
둔다. 시험 파일끼리 import하지 않고 여기서 가져온다(#8061 구조 래칫).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import httpx

from app.auth import SESSION_COOKIE, create_session_token
from app.config import Settings
from app.history import _user_id
from app.main import create_app
from app.platform_admin_roles import D1PlatformAdminRoleStore

ROOT = Path(__file__).resolve().parents[2]
BASE = "https://chat.padiem.test"
MIGRATION_MEMBERSHIP = ROOT / "migrations" / "037_b66_admin_memberships.sql"
MIGRATION_ROLES = ROOT / "migrations" / "052_platform_admin_roles.sql"
MIGRATION_SELECTION = ROOT / "migrations" / "059_account_model_selection.sql"

OPERATOR_EMAIL = "operator@example.test"
ADMIN_EMAIL = "admin@example.test"
PLUS_EMAIL = "plus@example.test"
FREE_EMAIL = "free@example.test"

AUTH_STATUS = "/api/auth/status"
MODEL_SELECTION = "/api/account/model-selection"


# ── a SQLite-backed stand-in for the canonical PADIEM_CHAT_DB D1 ────────────


class Statement:
    def __init__(self, db, sql, params=()):
        self.db, self.sql, self.params = db, sql, params

    def bind(self, *params):
        return Statement(self.db, self.sql, params)

    async def first(self):
        row = self.db.conn.execute(self.sql, self.params).fetchone()
        return dict(row) if row else None

    async def run(self):
        cursor = self.db.conn.execute(self.sql, self.params)
        return SimpleNamespace(
            results=[dict(row) for row in cursor.fetchall()],
            meta={"changes": cursor.rowcount},
        )


class SqliteD1:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")

    def prepare(self, sql):
        return Statement(self, sql)

    async def batch(self, statements):
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            results = []
            for statement in statements:
                cursor = self.conn.execute(statement.sql, statement.params)
                results.append(
                    SimpleNamespace(
                        results=[dict(row) for row in cursor.fetchall()],
                        meta={"changes": cursor.rowcount},
                    )
                )
            self.conn.execute("COMMIT")
            return results
        except Exception:
            self.conn.execute("ROLLBACK")
            raise


def seed_db():
    """The Production shape: one operator, one stored ADMIN, two members."""
    db = SqliteD1()
    db.conn.executescript(
        """
        CREATE TABLE users(
            id TEXT PRIMARY KEY, auth_provider TEXT NOT NULL,
            provider_subject TEXT NOT NULL, email TEXT NOT NULL,
            display_name TEXT NOT NULL, picture_url TEXT NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE password_credentials(
            user_id TEXT PRIMARY KEY, username TEXT NOT NULL,
            password_hash TEXT NOT NULL DEFAULT '',
            failed_attempts INTEGER NOT NULL DEFAULT 0,
            locked_until TEXT, created_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        );
        """
    )
    ids = {
        "operator": _user_id("google-operator"),
        "admin": _user_id("google-admin"),
        "plus": _user_id("google-plus"),
        "free": _user_id("google-free"),
    }
    for key, email in (
        ("operator", OPERATOR_EMAIL),
        ("admin", ADMIN_EMAIL),
        ("plus", PLUS_EMAIL),
        ("free", FREE_EMAIL),
    ):
        db.conn.execute(
            "INSERT INTO users VALUES (?,?,?,?,?,?,?,?)",
            (
                ids[key], "google", f"google-{key}", email, "Account", "",
                "2026-10-01T00:00:00Z", "2026-10-01T00:00:00Z",
            ),
        )
    db.conn.executescript(MIGRATION_MEMBERSHIP.read_text(encoding="utf-8"))
    # The stored administrator is a pending FREE member: the exact Production
    # state that showed the administrator menu next to a Free-only picker.
    db.conn.execute(
        "UPDATE b66_memberships SET status='pending', tier='FREE' WHERE user_id=?",
        (ids["admin"],),
    )
    db.conn.execute(
        "UPDATE b66_memberships SET status='approved', tier='PLUS' WHERE user_id=?",
        (ids["plus"],),
    )
    db.conn.execute(
        "UPDATE b66_memberships SET status='approved', tier='FREE' WHERE user_id=?",
        (ids["free"],),
    )
    db.conn.executescript(MIGRATION_ROLES.read_text(encoding="utf-8"))
    db.conn.executescript(MIGRATION_SELECTION.read_text(encoding="utf-8"))
    return db, ids


def settings() -> Settings:
    return Settings.from_values(
        runtime_mode="b14",
        b14_base_url="https://b14.internal",
        auth_mode="password",
        public_base_url=BASE,
        session_secret="5483-entitlement-alignment-session-secret",
    )


class _HistoryStore:
    """The minimal account projection the auth status route needs."""

    async def get_user(self, user_id):
        from app.history import UserProfile

        return UserProfile(
            id=user_id,
            email="member@example.test",
            display_name="Account",
            picture_url="",
        )

    async def find_password_credential_by_user_id(self, user_id):
        return None


def build_app(db):
    return create_app(
        settings=settings(),
        history_store=_HistoryStore(),
        d1_binding=db,
        b66_admin_google_email=OPERATOR_EMAIL,
        central_model_admin_google_email=OPERATOR_EMAIL,
        platform_admin_role_store=D1PlatformAdminRoleStore(db),
    )


async def grant_admin_role(db, ids):
    """Grant the stored platform role through the reviewed role store."""
    store = D1PlatformAdminRoleStore(db)
    await store.assign(
        actor_user_id=ids["operator"], target_user_id=ids["admin"], role="ADMIN"
    )


def cookies(app, uid):
    return {SESSION_COOKIE: create_session_token(app.state.settings, uid, canonical_session_id="session_test_a")}


def client_for(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE)
