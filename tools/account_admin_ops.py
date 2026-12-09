"""Official operator tool for member tier and admin-role changes (#9597).

Changes go through the app's own audited functions only:
``b66_member_admin.set_access`` writes the membership row and its immutable
audit receipt in one batch, and ``platform_admin_roles.assign`` writes the
role row and its audit row in one batch. This tool never issues its own
UPDATE/INSERT for those tables.

Default is a dry run: it shows what would change and writes nothing.
``--apply`` performs the change. A non-empty ``--reason`` is mandatory and
is recorded in the separate ops audit table below; the actor marker is
``ops-tool``.

Database location comes from ``--db`` or ``ACCOUNT_ADMIN_DB``. No path is
stored in this repository. Emails are masked in output; secrets never print.

Usage:
    python tools/account_admin_ops.py set-tier --member <usr_id> --tier plus --reason "..."
    python tools/account_admin_ops.py set-tier --member <usr_id> --tier plus --reason "..." --apply
    python tools/account_admin_ops.py assign-role --member <usr_id> --role ADMIN --actor <usr_id> --reason "..." [--apply]
"""
from __future__ import annotations

import argparse
import asyncio
import os
import re
import sqlite3
import sys
from pathlib import Path

ACTOR_MARKER = "ops-tool"
TIER_CHOICES = ("free", "plus", "pro", "max")
ROLE_CHOICES = ("ADMIN", "SUPER_ADMIN", "VIEW_ONLY")
_UID = re.compile(r"^usr_[a-f0-9]{32}$")


def mask_email(email: str) -> str:
    """First two characters of the local part, ***, then the domain."""
    if not isinstance(email, str) or "@" not in email:
        return "***"
    local, _, domain = email.partition("@")
    return f"{local[:2]}***@{domain}"


def resolve_db_path(explicit: str | None) -> Path:
    raw = explicit or os.environ.get("ACCOUNT_ADMIN_DB", "")
    if not raw or not raw.strip():
        raise SystemExit("error: database path required (--db or ACCOUNT_ADMIN_DB)")
    return Path(raw.strip())


def load_app():
    """Import the chat app modules from the repository layout."""
    root = Path(__file__).resolve().parents[1]
    app_dir = root / "apps" / "padiem-chat"
    if str(app_dir) not in sys.path:
        sys.path.insert(0, str(app_dir))
    from app.b66_member_admin import D1B66MemberAdminStore
    from app.platform_admin_roles import D1PlatformAdminRoleStore
    return D1B66MemberAdminStore, D1PlatformAdminRoleStore


class _Statement:
    def __init__(self, db, sql, params=()):
        self.db, self.sql, self.params = db, sql, params

    def bind(self, *params):
        return _Statement(self.db, self.sql, params)

    async def first(self):
        row = self.db.conn.execute(self.sql, self.params).fetchone()
        return dict(row) if row else None

    async def run(self):
        cursor = self.db.conn.execute(self.sql, self.params)
        from types import SimpleNamespace
        return SimpleNamespace(
            results=[dict(r) for r in cursor.fetchall()],
            meta={"changes": cursor.rowcount},
        )


class SqliteD1:
    """D1-shaped surface over a local SQLite file (same shape as app tests)."""

    def __init__(self, path: Path):
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row

    def prepare(self, sql):
        return _Statement(self, sql)

    async def batch(self, statements):
        def execute_batch():
            results = []
            for statement in statements:
                cursor = self.conn.execute(statement.sql, statement.params)
                from types import SimpleNamespace
                results.append(SimpleNamespace(
                    results=[dict(r) for r in cursor.fetchall()],
                    meta={"changes": cursor.rowcount},
                ))
            return results

        # An outer ops transaction keeps the app change and its reason together.
        if self.conn.in_transaction:
            return execute_batch()
        with self.conn:
            return execute_batch()


def ensure_ops_audit(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS account_admin_ops_audit ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "actor TEXT NOT NULL, action TEXT NOT NULL, "
        "target_user_id TEXT NOT NULL, detail TEXT NOT NULL, "
        "reason TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
    )


def record_ops_audit(db: SqliteD1, *, action: str, target: str, detail: str, reason: str) -> None:
    ensure_ops_audit(db.conn)
    db.conn.execute(
        "INSERT INTO account_admin_ops_audit (actor, action, target_user_id, detail, reason) "
        "VALUES (?, ?, ?, ?, ?)",
        (ACTOR_MARKER, action, target, detail, reason),
    )


async def _apply_with_ops_audit(db, *, action, target, detail, reason, operation):
    """Apply the app change and its reason in one SQLite transaction."""
    db.conn.execute("BEGIN IMMEDIATE")
    try:
        result = await operation()
        record_ops_audit(db, action=action, target=target, detail=detail, reason=reason)
        db.conn.commit()
    except BaseException:
        if db.conn.in_transaction:
            db.conn.rollback()
        raise
    return result


def member_email(db: SqliteD1, user_id: str) -> str:
    row = db.conn.execute("SELECT email FROM users WHERE id=?", (user_id,)).fetchone()
    return str(row["email"]) if row else ""


async def run_set_tier(args) -> int:
    if not args.reason or not args.reason.strip():
        print("error: --reason is required and must not be empty", file=sys.stderr)
        return 2
    if not _UID.fullmatch(args.member):
        print("error: --member must be a canonical usr_ id", file=sys.stderr)
        return 2
    tier = args.tier.upper()
    D1B66MemberAdminStore, _ = load_app()
    db = SqliteD1(resolve_db_path(args.db))
    try:
        store = D1B66MemberAdminStore(db)
        before = await store.access_for_user(args.member)
        if before is None:
            print("error: member not found", file=sys.stderr)
            return 2
        email = mask_email(member_email(db, args.member))
        detail = f"tier {before['tier']} -> {tier} (status {before['status']})"
        if not args.apply:
            print(f"[dry-run] set-tier member={args.member} email={email} {detail}")
            print("[dry-run] no changes written; re-run with --apply to apply")
            return 0
        result = await _apply_with_ops_audit(
            db, action="set-tier", target=args.member, detail=detail,
            reason=args.reason.strip(),
            operation=lambda: store.set_access(
                actor_id=_ops_actor_id(),
                user_id=args.member,
                status=str(before["status"]),
                tier=tier,
                expected_revision=int(before["revision"]),
            ),
        )
        print(f"[applied] set-tier member={args.member} email={email} {detail} revision={result['revision']}")
        return 0
    finally:
        db.conn.close()


_ops_actor_cache: str | None = None


def _ops_actor_id() -> str:
    """A stable usr_ id for the ops marker row.

    The membership store requires a canonical-shaped actor id. The tool uses
    a fixed sentinel id derived from the marker so audit rows read as tool
    actions, while the human-readable actor stays ``ops-tool`` in the ops
    audit table.
    """
    global _ops_actor_cache
    if _ops_actor_cache is None:
        import hashlib
        digest = hashlib.sha256(ACTOR_MARKER.encode("utf-8")).hexdigest()[:32]
        _ops_actor_cache = f"usr_{digest}"
    return _ops_actor_cache


async def run_assign_role(args) -> int:
    if not args.reason or not args.reason.strip():
        print("error: --reason is required and must not be empty", file=sys.stderr)
        return 2
    if not _UID.fullmatch(args.member):
        print("error: --member must be a canonical usr_ id", file=sys.stderr)
        return 2
    if args.apply and (not _UID.fullmatch(args.actor or "") or args.actor == args.member):
        print("error: --apply requires a different canonical --actor usr_ id", file=sys.stderr)
        return 2
    _, D1PlatformAdminRoleStore = load_app()
    db = SqliteD1(resolve_db_path(args.db))
    try:
        store = D1PlatformAdminRoleStore(db)
        current = await store.role_for(args.member)
        if await store._canonical_user(args.member) is None:
            print("error: member not found or not a canonical account", file=sys.stderr)
            return 2
        email = mask_email(member_email(db, args.member))
        detail = f"role {current or 'none'} -> {args.role}"
        if not args.apply:
            print(f"[dry-run] assign-role member={args.member} email={email} {detail}")
            print("[dry-run] no changes written; re-run with --apply to apply")
            return 0
        assignment = await _apply_with_ops_audit(
            db, action="assign-role", target=args.member, detail=detail,
            reason=args.reason.strip(),
            operation=lambda: store.assign(
                actor_user_id=args.actor,
                target_user_id=args.member,
                role=args.role,
            ),
        )
        print(f"[applied] assign-role member={args.member} email={email} {detail} updated_at={assignment.updated_at}")
        return 0
    finally:
        db.conn.close()


async def _target_missing(store, user_id: str) -> bool:
    return await store._canonical_user(user_id) is None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="account_admin_ops")
    parser.add_argument("--db", default=None, help="SQLite database path (or ACCOUNT_ADMIN_DB)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_tier = sub.add_parser("set-tier")
    p_tier.add_argument("--member", required=True)
    p_tier.add_argument("--tier", required=True, choices=TIER_CHOICES)
    p_tier.add_argument("--reason", required=True)
    p_tier.add_argument("--apply", action="store_true")
    p_tier.add_argument("--db", dest="sub_db", default=None)

    p_role = sub.add_parser("assign-role")
    p_role.add_argument("--member", required=True)
    p_role.add_argument("--role", required=True, choices=ROLE_CHOICES)
    p_role.add_argument("--actor", default=None,
                        help="canonical operator usr_ id, required and different from --member with --apply")
    p_role.add_argument("--reason", required=True)
    p_role.add_argument("--apply", action="store_true")
    p_role.add_argument("--db", dest="sub_db", default=None)
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    # --db may appear before or after the subcommand; either position wins
    # over the environment fallback.
    args.db = getattr(args, "sub_db", None) or getattr(args, "db", None) or os.environ.get("ACCOUNT_ADMIN_DB")
    if args.command == "set-tier":
        return asyncio.run(run_set_tier(args))
    return asyncio.run(run_assign_role(args))


if __name__ == "__main__":
    raise SystemExit(main())
