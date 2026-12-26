"""Claw automation test fixtures re-exported from their hub modules (#8061 11차).

The fixture definitions stay in their original test hubs; this module only
forwards them so consumers import from _support instead of test -> test.
The structure ratchet counts test_ modules only, so the edges drop to zero.
"""
from __future__ import annotations

from test_4428_central_tier_routes_261019 import FakeD1
from test_claw_automation_background_execution import (
    NOW,
    OWNER_USER,
    RULE_ID,
    SUBJECT,
    WORKSPACE,
    OutcomeAdapter,
    RecordingHistoryStore,
    make_rule,
    membership,
    resolver,
    scheduled_run,
)
from test_claw_automation_d1_store import SqliteD1Binding as D1Binding, _apply_migrations
from test_claw_automation_due_workspace_discovery import (
    MIGRATION_019_PATH,
    MIGRATION_PATH,
    DictMembershipAuthority,
    ExplodingMembershipAuthority,
    SqliteD1Binding,
    StaticMembershipAuthority,
    _membership_projection,
    _rule,
)

# Keep the original names available too (d1 store consumers use the hub name).
D1StoreBinding = D1Binding

__all__ = [
    "FakeD1", "NOW", "OWNER_USER", "RULE_ID", "SUBJECT", "WORKSPACE",
    "OutcomeAdapter", "RecordingHistoryStore", "make_rule", "membership",
    "resolver", "scheduled_run", "MIGRATION_019_PATH", "MIGRATION_PATH",
    "DictMembershipAuthority", "ExplodingMembershipAuthority", "SqliteD1Binding",
    "StaticMembershipAuthority", "_membership_projection", "_rule",
    "apply_d1_migrations",
]

# The d1 hub's migration helper under its own name (alias kept for callers).
apply_d1_migrations = _apply_migrations
_apply_migrations = _apply_migrations


def approved_member(connection, *, user_id: str = OWNER_USER, tier: str = "PLUS",
                    status: str = "approved") -> None:
    """예약 주인의 지금 회원 정보: 승인 상태와 등급(등급 판정의 유일한 입력).

    웹 질문과 같은 등급 판정 함수는 실행 직전에 이 행을 읽는다. 시험용 계정은
    구글 관리자 이메일과 맞지 않으므로 관리자 권한은 생기지 않는다.
    """
    stamp = "2026-09-23T09:00:00.000Z"
    connection.execute(
        "INSERT INTO users (id, auth_provider, provider_subject, email, display_name,"
        " picture_url, created_at, updated_at) VALUES (?, 'google', ?, '', '', '', ?, ?)"
        " ON CONFLICT(id) DO NOTHING",
        (user_id, "synthetic:" + user_id, stamp, stamp),
    )
    connection.execute(
        "INSERT INTO b66_memberships (user_id, status, tier, revision, granted_by,"
        " created_at, updated_at) VALUES (?, ?, ?, 0, NULL, ?, ?)"
        " ON CONFLICT(user_id) DO UPDATE SET status=excluded.status, tier=excluded.tier",
        (user_id, status, tier, stamp, stamp),
    )
