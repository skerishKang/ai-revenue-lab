"""예약 실행은 그 예약 주인의 지금 등급과 그 등급의 순서로 모델 서버 요청을 만든다.

등급은 웹 질문이 회원의 등급을 정하는 그 함수(``member_grade_access.verified_member_grade``,
승인 게이트 ``b66_quote_routes._member_access``)로 실행 직전에 정해진다. 시험은
판정 함수만 부르지 않고, 실제 P01 어댑터가 만들어 러너(=모델 서버)로 넘기는 요청의
``agent.model_policy`` 에 실린 모델과 등급을 확인한다. 합성 등록부 문서만 쓰고 실제
모델·공급자·네트워크는 부르지 않는다.
"""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from kagent.claw_automation import (
    ClawAutomationOutputType,
    ClawScheduleExpression,
    ClawScheduleKind,
    ClawScheduledRunStatus,
    _derived_occurrence_id,
)
from kagent.contracts import (
    ClawRunStatus,
    ExecutionMode,
    NetworkPolicy,
    ResourceClass,
    SandboxLease,
)
from kagent.p01_adapter import P01_AGENT_ID, P01CoreOrchestrationAdapter
from padiem_ai_core.b14_execution import B14RouteMetadata
from padiem_ai_core.contracts import RunMetadata, RunStatus
from padiem_ai_core.execution_runtime import ExecutionResult
from padiem_ai_core.orchestration import OrchestrationResult
from padiem_ai_core.orchestration_events import (
    OrchestrationEventKind,
    public_orchestration_event,
)
from padiem_control_plane.auth_sessions import AuthSessionState, AuthSessionSnapshot
from padiem_control_plane.contracts import CanonicalSubjectRef, SubjectType
from padiem_control_plane.product_tier_routes import ProductTierLabel
from padiem_control_plane.product_tier_routes_private import effective_active_route_for
from padiem_control_plane.tenants import (
    TenantMembership,
    TenantMembershipRole,
    TenantMembershipState,
)

from app import local_scheduled_automation as lsa
from app import tier_order_runtime
from app.b66_member_admin import D1B66MemberAdminStore
from app.claw_automation_store import D1ClawAutomationStore
from app.d1_sqlite import SqliteD1
from app.local_cpython import apply_migrations
from app.local_scheduled_automation import run_scheduled_automation_tick
from _support.claw_automation import (
    NOW,
    OWNER_USER,
    RULE_ID,
    SUBJECT,
    WORKSPACE,
    approved_member,
    make_rule,
    scheduled_run,
)

SECOND_RULE_ID = "rule_s2f5b_2"
OWNER_TWO = "usr_" + "8" * 32
SUBJECT_TWO = "sub_" + "8" * 32
OWNER_REF_TWO = "owner-ref-synthetic-2"
EVERY_MINUTE = ClawScheduleExpression(ClawScheduleKind.CRON, "* * * * *", "UTC")

#: 합성 등록부 문서의 등급별 첫 모델. 실제 모델 이름이 아니다.
REGISTRY_MODELS = {
    "free": "example-a/alpha",
    "plus": "example-b/gamma",
    "pro": "example-a/beta",
    "max": "example-b/delta",
    "admin": "example-b/delta",
}
GRADE_LABELS = {
    "free": ProductTierLabel.FREE,
    "plus": ProductTierLabel.PLUS,
    "pro": ProductTierLabel.PRO,
    "max": ProductTierLabel.MAX,
}
MEMBER_TIERS = {"free": "FREE", "plus": "PLUS", "pro": "PRO", "max": "MAX"}


def _registry_document() -> dict:
    def row(model_id: str) -> dict:
        provider_id, upstream = model_id.split("/", 1)
        return {
            "id": model_id, "provider_id": provider_id, "upstream_model": upstream,
            "display_name": upstream.upper(), "provider_name": provider_id.upper(),
            "capabilities": ["chat"], "context_window": 8192,
            "input_price_usd_per_1m": 0.0, "output_price_usd_per_1m": 0.0,
            "source": "synthetic", "source_checked_at": "2026-12-01", "enabled": True,
        }

    models = sorted(set(REGISTRY_MODELS.values()))

    def fallback_for(primary: str) -> list[str]:
        return [model for model in models if model != primary][:1]

    return {
        "version": "padiem.models.private.v1",
        "comment": "Synthetic catalog for the scheduled owner-grade suite.",
        "providers": {
            "example-a": {
                "base_origin": "https://example-a.example.invalid/v1",
                "allowed_hosts": ["example-a.example.invalid"],
                "credential_binding": "PADIEM_B14_CREDENTIAL_01",
            },
            "example-b": {
                "base_origin": "https://example-b.example.invalid/v1",
                "allowed_hosts": ["example-b.example.invalid"],
                "credential_binding": "PADIEM_B14_CREDENTIAL_02",
            },
        },
        "models": [row(model_id) for model_id in models],
        "tiers": {
            grade: {"primary": REGISTRY_MODELS[grade],
                    "fallback": fallback_for(REGISTRY_MODELS[grade])}
            for grade in ("free", "plus", "pro", "max", "admin")
        },
    }


@pytest.fixture(autouse=True)
def _fresh_process_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """각 시험은 새 틱 프로세스다: 저장된 순서 없음, 정리 미실행, 합성 등록부."""
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps(_registry_document()), encoding="utf-8")
    registry.chmod(0o600)
    monkeypatch.setenv("PADIEM_MODELS_REGISTRY", str(registry))
    monkeypatch.delenv("PADIEM_MODELS_REGISTRY_OVERRIDE", raising=False)
    monkeypatch.delenv("B66_ADMIN_GOOGLE_EMAIL", raising=False)
    monkeypatch.delenv("PADIEM_CENTRAL_MODEL_ADMIN_GOOGLE_EMAIL", raising=False)
    monkeypatch.delenv("PADIEM_SUPER_ADMIN_GOOGLE_EMAIL", raising=False)
    monkeypatch.setattr(lsa, "_ABANDONED_RUNS_CHECKED", False)
    monkeypatch.setattr(lsa, "_STARTUP_TIER_ORDER_READY", False)
    monkeypatch.setattr(lsa, "_tier_order_source", lambda env: None)
    tier_order_runtime.reset()
    yield
    tier_order_runtime.reset()


class _Identity:
    """주인 후보 subject -> 상품 사용자. 주인이 둘이면 각자 자기 세션을 돌려준다."""

    def __init__(self, users: dict[str, str] | None = None) -> None:
        self.users = dict(users or {SUBJECT: OWNER_USER})
        self.membership_calls = 0

    async def resolve_active_tenant_membership(
        self, *, tenant_id: str, canonical_subject_id: str, now=None, **kwargs
    ):
        self.membership_calls += 1
        return TenantMembership(
            tenant_id=tenant_id, canonical_subject_id=canonical_subject_id,
            state=TenantMembershipState.ACTIVE, role=TenantMembershipRole.OWNER,
            created_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
        )

    async def resolve_product_user_for_subject(self, *, product_id: str, canonical_subject_id: str):
        assert product_id == "b62"
        return self.users[canonical_subject_id]

    async def resolve_current_auth_session(
        self, *, product_id: str, product_user_id: str, now=None, **kwargs
    ):
        subject = next(key for key, value in self.users.items() if value == product_user_id)
        return AuthSessionSnapshot(
            session_id="authsession:b54:owner-grade", product_id=product_id,
            subject=CanonicalSubjectRef(subject_type=SubjectType.USER, subject_id=subject),
            issued_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
            expires_at=datetime(2035, 1, 1, tzinfo=timezone.utc),
            state=AuthSessionState.ACTIVE, revision=1, tenant_id=WORKSPACE,
        )


def _completed_result(request):
    """러너가 돌려주는 완료 결과: 실제 어댑터가 만든 요청에 실려 온다."""
    events = tuple(
        public_orchestration_event(
            event_id=f"evt_{sequence:03d}", run_id="orch_owner_grade_001",
            trace_id=request.context.trace_id, app_id=request.app_id, kind=kind,
            sequence=sequence, message=None,
            timestamp_iso="2026-12-22T00:00:00+00:00",
        )
        for sequence, kind in enumerate(
            (OrchestrationEventKind.RUN_STARTED, OrchestrationEventKind.RUN_COMPLETED), start=1)
    )
    return OrchestrationResult(
        execution_result=ExecutionResult(
            answer="bounded answer",
            route=B14RouteMetadata(),
            metadata=RunMetadata(
                trace_id=request.context.trace_id, app_id=request.app_id,
                agent_id=P01_AGENT_ID, session_id=request.execution_request.session_id,
                status=RunStatus.COMPLETED,
            ),
        ),
        context=request.context, app_id=request.app_id, subject_id=request.subject_id,
        plan=None, activated_skill=None, resolved_tool_ids=(), evidence_graph=None,
        claim_assessments=(), grounded_citations=(), events=events,
    )


class _RecordingRunner:
    def __init__(self) -> None:
        self.requests: list[object] = []

    async def run(self, request):
        self.requests.append(request)
        return _completed_result(request)


class _WireAdapter:
    """티크가 넘긴 등급·모델 인자로 실제 P01 어댑터가 요청을 만들게 한다.

    클라우드 실행은 샌드박스 임대가 있어야 어댑터가 요청을 만든다. 여기서는
    그 실행 하나의 임대를 시험이 쥐여 주고, 어댑터가 러너에게 넘긴 요청을 본다.
    """

    def __init__(self) -> None:
        self.runner = _RecordingRunner()
        self.real = P01CoreOrchestrationAdapter(self.runner)

    async def execute(self, run, *, lease=None, product_tier=None, central_route_model_id=None):
        if run.status is ClawRunStatus.QUEUED:
            run.transition(ClawRunStatus.PREPARING, summary="prepared")
        # 어댑터의 임대 시계는 실제 시각이다: 이 실행 하나에 지금 살아 있는 임대를 준다.
        now = datetime.now(timezone.utc)
        given = SandboxLease(
            lease_id="lease-owner-grade-1", run_id=run.run_id,
            execution_mode=ExecutionMode.CLOUD, resource_class=ResourceClass.STANDARD,
            network_policy=NetworkPolicy.OFF, writable_workspace=False,
            created_at=now - timedelta(minutes=1), expires_at=now + timedelta(hours=1),
        )
        return await self.real.execute(
            run, lease=given, product_tier=product_tier,
            central_route_model_id=central_route_model_id,
        )

    def wire(self) -> list[tuple[str, str, str]]:
        """(실행 id, 모델 서버 요청에 실린 등급, 실린 모델) 목록."""
        out = []
        for request in self.runner.requests:
            policy = request.execution_request.agent.model_policy
            out.append((request.execution_request.session_id, policy["product_tier"], policy["model"]))
        return out


class _FakeOrderSource:
    def __init__(self, payload=None) -> None:
        self.payload = payload
        self.fetches = 0

    async def fetch(self):
        self.fetches += 1
        return self.payload

    async def aclose(self) -> None:
        self.fetches += 0


def _connect(tmp_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(
        str(tmp_path / "chat.sqlite3"), isolation_level=None, check_same_thread=False,
    )
    connection.row_factory = sqlite3.Row
    apply_migrations(connection)
    return connection


async def _seed(tmp_path: Path, *rules, tier: str = "PLUS", status: str = "approved",
                extra_members: tuple[tuple[str, str, str], ...] = ()) -> None:
    connection = _connect(tmp_path)
    try:
        approved_member(connection, tier=tier, status=status)
        for user_id, member_tier, member_status in extra_members:
            approved_member(connection, user_id=user_id, tier=member_tier, status=member_status)
        store = D1ClawAutomationStore(SqliteD1(connection))
        for rule in rules:
            await store.save_rule(rule)
    finally:
        connection.close()


def _env(tmp_path: Path, **overrides) -> dict[str, str]:
    base = {"PADIEM_CHAT_LOCAL_DATA_DIR": str(tmp_path)}
    base.update(overrides)
    return base


async def _runs(tmp_path: Path):
    connection = _connect(tmp_path)
    try:
        store = D1ClawAutomationStore(SqliteD1(connection))
        return await store.list_runs(WORKSPACE)
    finally:
        connection.close()


def _run_id(rule_id: str, minute: datetime) -> str:
    return _derived_occurrence_id("sched_run", WORKSPACE, rule_id, minute)


def _history_rows(tmp_path: Path) -> list[sqlite3.Row]:
    connection = _connect(tmp_path)
    try:
        return list(connection.execute(
            "SELECT channel, status, result_summary FROM claw_run_history ORDER BY rowid"
        ).fetchall())
    finally:
        connection.close()


def _record_notifications(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """터미널 투영이 기기 알림을 부를 때마다 적는다(실제 전송은 없다)."""
    from app import claw_automation_background_execution as background

    calls: list[dict] = []

    async def _record(**kwargs):
        calls.append(kwargs)
        return None

    monkeypatch.setattr(background, "notify_terminal_run", _record)
    return calls


def _set_member(tmp_path: Path, *, status: str, tier: str | None = None) -> None:
    connection = _connect(tmp_path)
    try:
        if tier is None:
            connection.execute(
                "UPDATE b66_memberships SET status=? WHERE user_id=?", (status, OWNER_USER))
        else:
            connection.execute(
                "UPDATE b66_memberships SET status=?, tier=? WHERE user_id=?",
                (status, tier, OWNER_USER))
    finally:
        connection.close()


async def _insert_pending(tmp_path: Path, rule, minute: datetime) -> str:
    """An earlier tick left this occurrence PENDING (its claim already exists)."""
    connection = _connect(tmp_path)
    try:
        store = D1ClawAutomationStore(SqliteD1(connection))
        run = scheduled_run(rule=rule, scheduled_time=minute)
        await store.record_run(run)
        return run.run_id
    finally:
        connection.close()


# ── 등급마다 그 등급의 모델과 등급이 요청에 실린다 ──────────────────────────

@pytest.mark.parametrize("grade", ["free", "plus", "pro", "max"])
async def test_each_member_grade_reaches_the_model_server_request(tmp_path: Path, grade: str):
    await _seed(tmp_path, make_rule(rule_id=RULE_ID), tier=MEMBER_TIERS[grade])
    adapter = _WireAdapter()

    outcome = await run_scheduled_automation_tick(
        _env(tmp_path), now=NOW, adapter=adapter, identity_authority=_Identity(),
    )

    assert (outcome.executed, outcome.skipped, outcome.failed) == (1, 0, 0)
    # 저장된 순서가 없으므로 그 등급의 등록부 순서(첫 모델)가 실린다.
    registry_model = effective_active_route_for(GRADE_LABELS[grade]).model_id
    assert registry_model == REGISTRY_MODELS[grade]
    assert adapter.wire() == [(_run_id(RULE_ID, NOW), grade, registry_model)]


async def test_an_admin_owner_goes_to_the_max_grade_like_the_web(tmp_path: Path):
    admin_email = "owner-admin@example.test"
    admin_subject = "sub_synthetic_admin_owner"
    admin_user = "usr_" + hashlib.sha256(("google:" + admin_subject).encode()).hexdigest()[:32]
    await _seed(tmp_path, make_rule(rule_id=RULE_ID), tier="FREE")
    connection = _connect(tmp_path)
    try:
        connection.execute(
            "INSERT INTO users (id, auth_provider, provider_subject, email, display_name,"
            " picture_url, created_at, updated_at)"
            " VALUES (?, 'google', ?, ?, '', '', ?, ?)"
            " ON CONFLICT(id) DO UPDATE SET email=excluded.email, provider_subject=excluded.provider_subject",
            (admin_user, admin_subject, admin_email,
             "2026-01-01T00:00:00.000Z", "2026-01-01T00:00:00.000Z"),
        )
        approved_member(connection, user_id=admin_user, tier="FREE", status="approved")
    finally:
        connection.close()
    adapter = _WireAdapter()

    outcome = await run_scheduled_automation_tick(
        _env(tmp_path, B66_ADMIN_GOOGLE_EMAIL=admin_email), now=NOW, adapter=adapter,
        identity_authority=_Identity({SUBJECT: admin_user}),
    )

    # 웹과 같다: 관리자 계정은 회원 등급이 FREE 여도 max 로 간다.
    assert (outcome.executed, outcome.skipped) == (1, 0)
    assert adapter.wire() == [(_run_id(RULE_ID, NOW), "max", REGISTRY_MODELS["max"])]


# ── 같은 분에 주인이 다른 두 예약 ──────────────────────────────────────────

async def test_two_owners_in_one_minute_each_get_their_own_grade(tmp_path: Path):
    await _seed(
        tmp_path,
        replace(make_rule(rule_id=RULE_ID), schedule=EVERY_MINUTE),
        replace(make_rule(rule_id=SECOND_RULE_ID, owner_ref=OWNER_REF_TWO,
                          canonical_subject_id=SUBJECT_TWO), schedule=EVERY_MINUTE),
        tier="PLUS",
        extra_members=((OWNER_TWO, "MAX", "approved"),),
    )
    adapter = _WireAdapter()

    outcome = await run_scheduled_automation_tick(
        _env(tmp_path), now=NOW, adapter=adapter,
        identity_authority=_Identity({SUBJECT: OWNER_USER, SUBJECT_TWO: OWNER_TWO}),
    )

    assert (outcome.executed, outcome.skipped, outcome.failed) == (2, 0, 0)
    assert sorted(adapter.wire()) == sorted([
        (_run_id(RULE_ID, NOW), "plus", REGISTRY_MODELS["plus"]),
        (_run_id(SECOND_RULE_ID, NOW), "max", REGISTRY_MODELS["max"]),
    ])


# ── 만든 뒤 등급이 바뀐 주인 ────────────────────────────────────────────────

async def test_a_tier_change_after_the_rule_was_made_is_used_on_the_next_run(tmp_path: Path):
    await _seed(tmp_path, replace(make_rule(rule_id=RULE_ID), schedule=EVERY_MINUTE), tier="PLUS")
    adapter = _WireAdapter()
    identity = _Identity()

    first = await run_scheduled_automation_tick(
        _env(tmp_path), now=NOW, adapter=adapter, identity_authority=identity,
    )
    assert first.executed == 1
    connection = _connect(tmp_path)
    try:
        connection.execute("UPDATE b66_memberships SET tier='PRO' WHERE user_id=?", (OWNER_USER,))
    finally:
        connection.close()
    second = await run_scheduled_automation_tick(
        _env(tmp_path), now=NOW + timedelta(minutes=1), adapter=adapter, identity_authority=identity,
    )

    assert second.executed == 1
    assert adapter.wire() == [
        (_run_id(RULE_ID, NOW), "plus", REGISTRY_MODELS["plus"]),
        (_run_id(RULE_ID, NOW + timedelta(minutes=1)), "pro", REGISTRY_MODELS["pro"]),
    ]


# ── 승인이 끊겼거나 이용이 멈춘 주인, 등급을 읽지 못한 주인 ─────────────────

@pytest.mark.parametrize("status", ["suspended", "pending"])
async def test_an_unapproved_owner_is_not_run_and_the_run_ends_with_a_reason(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, status: str,
):
    await _seed(tmp_path, make_rule(rule_id=RULE_ID), tier="PLUS", status=status)
    adapter = _WireAdapter()
    caplog.set_level(logging.INFO, logger="app.local_scheduled_automation")

    outcome = await run_scheduled_automation_tick(
        _env(tmp_path), now=NOW, adapter=adapter, identity_authority=_Identity(),
    )

    assert (outcome.executed, outcome.skipped, outcome.failed) == (0, 1, 0)
    assert adapter.runner.requests == []
    assert "owner_membership_not_approved=1" in caplog.text
    runs = await _runs(tmp_path)
    assert [(run.status, run.error_message) for run in runs] == [
        (ClawScheduledRunStatus.FAILED, "이용 승인이 없어 실행하지 않았습니다")
    ]
    history = _history_rows(tmp_path)
    assert [(row["status"].lower(), row["result_summary"]) for row in history] == [
        ("failed", "이용 승인이 없어 실행하지 않았습니다")
    ]


async def test_an_unreadable_grade_is_not_run_and_the_reason_is_recorded(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch,
):
    await _seed(tmp_path, make_rule(rule_id=RULE_ID), tier="MAX")
    adapter = _WireAdapter()
    caplog.set_level(logging.INFO, logger="app.local_scheduled_automation")

    async def _unreadable(self, user_id):
        raise RuntimeError("member store unavailable")

    monkeypatch.setattr(D1B66MemberAdminStore, "runtime_access", _unreadable)

    outcome = await run_scheduled_automation_tick(
        _env(tmp_path), now=NOW, adapter=adapter, identity_authority=_Identity(),
    )

    assert (outcome.executed, outcome.skipped, outcome.failed) == (0, 1, 0)
    assert adapter.runner.requests == []
    assert "owner_grade_unavailable=1" in caplog.text
    assert [run.status for run in await _runs(tmp_path)] == [ClawScheduledRunStatus.PENDING]


async def test_an_unbuildable_grade_authority_runs_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch,
):
    """등급 판정 권위 자체를 만들지 못하면 어느 등급으로도 실행하지 않는다."""
    await _seed(tmp_path, make_rule(rule_id=RULE_ID), tier="MAX")
    adapter = _WireAdapter()
    caplog.set_level(logging.INFO, logger="app.local_scheduled_automation")

    def _broken(env, db):
        raise RuntimeError("member authority unavailable")

    monkeypatch.setattr(lsa, "build_run_grade_authority", _broken)

    outcome = await run_scheduled_automation_tick(
        _env(tmp_path), now=NOW, adapter=adapter, identity_authority=_Identity(),
    )

    assert (outcome.executed, outcome.skipped, outcome.failed) == (0, 1, 0)
    assert adapter.runner.requests == []
    assert "owner_grade_unavailable=1" in caplog.text
    assert [run.status for run in await _runs(tmp_path)] == [ClawScheduledRunStatus.PENDING]


# ── 저장된 등급 순서: 등급마다 자기 순서의 첫 모델 ──────────────────────────

async def test_a_stored_order_gives_each_grade_its_own_first_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    stored = {"free": "example-b/gamma", "plus": "example-a/beta",
              "pro": "example-b/delta", "max": "example-b/delta"}
    source = _FakeOrderSource(payload={
        "effective": {
            grade: {"order": [stored[grade], REGISTRY_MODELS[grade]], "image_order": []}
            for grade in stored
        },
    })
    monkeypatch.setattr(lsa, "_tier_order_source", lambda env: source)
    await _seed(
        tmp_path,
        replace(make_rule(rule_id=RULE_ID), schedule=EVERY_MINUTE),
        replace(make_rule(rule_id=SECOND_RULE_ID, owner_ref=OWNER_REF_TWO,
                          canonical_subject_id=SUBJECT_TWO), schedule=EVERY_MINUTE),
        tier="PLUS",
        extra_members=((OWNER_TWO, "FREE", "approved"),),
    )
    adapter = _WireAdapter()

    outcome = await run_scheduled_automation_tick(
        _env(tmp_path), now=NOW, adapter=adapter,
        identity_authority=_Identity({SUBJECT: OWNER_USER, SUBJECT_TWO: OWNER_TWO}),
    )

    assert (outcome.executed, outcome.skipped) == (2, 0)
    assert source.fetches == 1
    assert sorted(adapter.wire()) == sorted([
        (_run_id(RULE_ID, NOW), "plus", stored["plus"]),
        (_run_id(SECOND_RULE_ID, NOW), "free", stored["free"]),
    ])


# ── 승인 없는 주인: 쌓지 않고 끝내고, 다시 승인해도 지난 실행은 돌지 않는다 ──

FIVE_MINUTES = ClawScheduleExpression(ClawScheduleKind.CRON, "*/5 * * * *", "UTC")
REFUSED_MESSAGE = "이용 승인이 없어 실행하지 않았습니다"
SKIPPED_MESSAGE = "제때 실행하지 못해 건너뛰었습니다"


async def test_a_suspended_owner_runs_nothing_until_approved_and_old_runs_never_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
):
    rule = replace(make_rule(rule_id=RULE_ID), schedule=FIVE_MINUTES)
    await _seed(tmp_path, rule, tier="PLUS", status="suspended")
    notifications = _record_notifications(monkeypatch)
    adapter = _WireAdapter()
    env = _env(tmp_path, PADIEM_CHAT_PUBLIC_BASE_URL="https://chat.example.test")
    caplog.set_level(logging.INFO, logger="app.local_scheduled_automation")

    outcomes = [
        await run_scheduled_automation_tick(
            env, now=NOW + timedelta(minutes=offset), adapter=adapter,
            identity_authority=_Identity(),
        )
        for offset in (0, 5, 10)
    ]
    assert [(item.executed, item.skipped, item.failed) for item in outcomes] == [
        (0, 1, 0), (0, 1, 0), (0, 1, 0)]
    assert adapter.runner.requests == []
    assert notifications == []
    runs = await _runs(tmp_path)
    assert [(run.scheduled_time, run.status, run.error_message) for run in runs] == [
        (NOW, ClawScheduledRunStatus.FAILED, REFUSED_MESSAGE),
        (NOW + timedelta(minutes=5), ClawScheduledRunStatus.FAILED, REFUSED_MESSAGE),
        (NOW + timedelta(minutes=10), ClawScheduledRunStatus.FAILED, REFUSED_MESSAGE),
    ]
    assert [_history_rows(tmp_path)[i]["result_summary"] for i in range(3)] == [REFUSED_MESSAGE] * 3
    assert caplog.text.count("owner_membership_not_approved=1") == 3

    # 다시 승인: 지난 세 실행은 돌지 않고 다음 정시만 돈다.
    _set_member(tmp_path, status="approved")
    later = await run_scheduled_automation_tick(
        env, now=NOW + timedelta(minutes=15), adapter=adapter,
        identity_authority=_Identity(),
    )
    assert (later.executed, later.skipped, later.failed) == (1, 0, 0)
    assert adapter.wire() == [
        (_run_id(RULE_ID, NOW + timedelta(minutes=15)), "plus", REGISTRY_MODELS["plus"])
    ]
    statuses = sorted((run.scheduled_time.minute, run.status.value) for run in await _runs(tmp_path))
    assert statuses == [(0, "failed"), (5, "failed"), (10, "failed"), (15, "completed")]
    # 거절에는 알림이 가지 않고, 실제로 돈 실행에만 한 번 간다.
    assert len(notifications) == 1
    assert notifications[0]["run_status"].lower() == "completed"


# ── 오래 멈췄다 켜진 타이머: 규칙마다 가장 최근 것만 실행 ────────────────────────

async def test_a_long_stop_runs_only_the_newest_occurrence_of_each_rule(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch,
):
    notifications = _record_notifications(monkeypatch)
    first = replace(make_rule(rule_id=RULE_ID), schedule=EVERY_MINUTE)
    second = replace(make_rule(rule_id=SECOND_RULE_ID, owner_ref=OWNER_REF_TWO,
                               canonical_subject_id=SUBJECT_TWO), schedule=EVERY_MINUTE)
    await _seed(tmp_path, first, second, tier="PLUS",
                extra_members=((OWNER_TWO, "PLUS", "approved"),))
    stale = []
    for minutes in (3, 2, 1):
        stale.append(await _insert_pending(tmp_path, first, NOW - timedelta(minutes=minutes)))
        stale.append(await _insert_pending(tmp_path, second, NOW - timedelta(minutes=minutes)))
    adapter = _WireAdapter()
    caplog.set_level(logging.INFO, logger="app.local_scheduled_automation")

    outcome = await run_scheduled_automation_tick(
        _env(tmp_path, PADIEM_CHAT_PUBLIC_BASE_URL="https://chat.example.test"), now=NOW,
        adapter=adapter,
        identity_authority=_Identity({SUBJECT: OWNER_USER, SUBJECT_TWO: OWNER_TWO}),
    )

    # 지금 분의 두 실행만 돌고, 밀린 여섯 실행은 건너뛰기로 끝난다.
    assert (outcome.executed, outcome.skipped, outcome.failed) == (2, 6, 0)
    assert sorted(wire[0] for wire in adapter.wire()) == sorted([
        _run_id(RULE_ID, NOW), _run_id(SECOND_RULE_ID, NOW)])
    runs = {run.run_id: run for run in await _runs(tmp_path)}
    for run_id in stale:
        assert (runs[run_id].status, runs[run_id].error_message) == (
            ClawScheduledRunStatus.FAILED, SKIPPED_MESSAGE)
    for run_id in (_run_id(RULE_ID, NOW), _run_id(SECOND_RULE_ID, NOW)):
        assert runs[run_id].status is ClawScheduledRunStatus.COMPLETED
    assert "stale_run_skipped=6" in caplog.text
    summaries = [row["result_summary"] for row in _history_rows(tmp_path)]
    assert summaries.count(SKIPPED_MESSAGE) == 6
    # 건너뛴 여섯에는 알림이 가지 않는다: 실제로 돈 두 실행만 알린다.
    assert len(notifications) == 2
    assert all(call["run_status"].lower() == "completed" for call in notifications)


async def test_a_same_minute_retry_and_a_daily_recovery_still_run(tmp_path: Path):
    """같은 분 재시도와 하루 한 번 예약의 복구는 그대로 돈다(그 규칙에 더 나중 실행이 없다)."""
    daily = replace(make_rule(rule_id=RULE_ID),
                    schedule=ClawScheduleExpression(ClawScheduleKind.CRON, "0 9 * * *", "UTC"))
    trigger = replace(make_rule(rule_id=SECOND_RULE_ID, owner_ref=OWNER_REF_TWO,
                                canonical_subject_id=SUBJECT_TWO), schedule=EVERY_MINUTE)
    await _seed(tmp_path, daily, trigger, tier="PLUS",
                extra_members=((OWNER_TWO, "PLUS", "approved"),))
    identity = _Identity({SUBJECT: OWNER_USER, SUBJECT_TWO: OWNER_TWO})
    # 같은 분에 보류됐던 PENDING: 그 규칙에는 더 나중 실행이 없으니 그대로 돈다.
    stranded = await _insert_pending(tmp_path, daily, NOW)
    adapter = _WireAdapter()
    same_minute = await run_scheduled_automation_tick(
        _env(tmp_path), now=NOW, adapter=adapter, identity_authority=identity,
    )
    assert (same_minute.executed, same_minute.skipped, same_minute.failed) == (2, 0, 0)
    runs = {run.run_id: run for run in await _runs(tmp_path)}
    assert runs[stranded].status is ClawScheduledRunStatus.COMPLETED
    assert sorted(wire[0] for wire in adapter.wire()) == sorted([
        stranded, _run_id(SECOND_RULE_ID, NOW)])

    # 하루 한 번 예약의 09:00 행이 남은 채 다음 분에 복구된다: 그 규칙의 더 나중 실행이
    # 아직 없으므로(같은 날 09:00 이 그 규칙의 최신이다) 그대로 돈다.
    next_day = NOW + timedelta(days=1)
    daily_row = await _insert_pending(tmp_path, daily, next_day)
    adapter = _WireAdapter()
    await run_scheduled_automation_tick(
        _env(tmp_path), now=next_day + timedelta(minutes=1), adapter=adapter,
        identity_authority=identity,
    )
    runs = {run.run_id: run for run in await _runs(tmp_path)}
    assert runs[daily_row].status is ClawScheduledRunStatus.COMPLETED
    assert sorted(wire[0] for wire in adapter.wire()) == sorted([
        daily_row, _run_id(SECOND_RULE_ID, next_day + timedelta(minutes=1))])


# ── 잠깐 읽기 실패: 다음 분에 성공, 다른 규칙은 밀리지 않는다 ──────────────────

async def test_a_transient_grade_read_failure_retries_next_minute_without_delaying_other_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
):
    first = replace(make_rule(rule_id=RULE_ID),
                    schedule=ClawScheduleExpression(ClawScheduleKind.CRON, "0 9 * * *", "UTC"))
    other = replace(make_rule(rule_id=SECOND_RULE_ID, owner_ref=OWNER_REF_TWO,
                              canonical_subject_id=SUBJECT_TWO), schedule=EVERY_MINUTE)
    await _seed(tmp_path, first, other, tier="PLUS",
                extra_members=((OWNER_TWO, "PLUS", "approved"),))
    adapter = _WireAdapter()
    identity = _Identity({SUBJECT: OWNER_USER, SUBJECT_TWO: OWNER_TWO})
    caplog.set_level(logging.INFO, logger="app.local_scheduled_automation")
    original = D1B66MemberAdminStore.runtime_access

    async def _fail_for_first_owner(self, user_id):
        if user_id == OWNER_USER:
            raise RuntimeError("member store unavailable")
        return await original(self, user_id)

    monkeypatch.setattr(D1B66MemberAdminStore, "runtime_access", _fail_for_first_owner)
    first_tick = await run_scheduled_automation_tick(
        _env(tmp_path), now=NOW, adapter=adapter, identity_authority=identity,
    )
    # 첫 규칙은 PENDING 으로 남고, 같은 작업 공간의 다른 규칙은 그대로 돈다.
    assert (first_tick.executed, first_tick.skipped, first_tick.failed) == (1, 1, 0)
    assert "owner_grade_unavailable=1" in caplog.text
    runs = {run.run_id: run for run in await _runs(tmp_path)}
    assert runs[_run_id(RULE_ID, NOW)].status is ClawScheduledRunStatus.PENDING
    assert runs[_run_id(SECOND_RULE_ID, NOW)].status is ClawScheduledRunStatus.COMPLETED
    assert [wire[0] for wire in adapter.wire()] == [_run_id(SECOND_RULE_ID, NOW)]

    # 다음 분: 읽기가 되는 다시 그 PENDING 행을 집어 실행한다(그 규칙의 더 나중 실행이 없다).
    monkeypatch.setattr(D1B66MemberAdminStore, "runtime_access", original)
    second_tick = await run_scheduled_automation_tick(
        _env(tmp_path), now=NOW + timedelta(minutes=1), adapter=adapter, identity_authority=identity,
    )
    assert (second_tick.executed, second_tick.skipped, second_tick.failed) == (2, 0, 0)
    runs = {run.run_id: run for run in await _runs(tmp_path)}
    assert runs[_run_id(RULE_ID, NOW)].status is ClawScheduledRunStatus.COMPLETED
    assert adapter.wire()[-1] == (_run_id(RULE_ID, NOW), "plus", REGISTRY_MODELS["plus"])
    assert sorted(wire[0] for wire in adapter.wire()[1:]) == sorted([
        _run_id(RULE_ID, NOW), _run_id(SECOND_RULE_ID, NOW + timedelta(minutes=1))])


# ── 웹과 예약: 같은 값, 같은 방법, 네 경우 비교 ────────────────────────────────

async def _web_decision(tmp_path: Path, user_id: str, env_extra: dict[str, str]):
    """웹 B66 질문 경로가 그 회원에게 내리는 결정: (등급) 또는 ('refused', 코드)."""
    from app.b66_member_admin import D1B66MemberAdminStore
    from app.b66_quote_routes import _member_access
    from app.claw_automation_run_grade import build_run_grade_authority
    from app.d1_sqlite import SqliteD1
    from app.member_grade_access import verified_member_grade
    from app.platform_admin_authority import PlatformAdminAuthority
    from app.platform_admin_roles import D1PlatformAdminRoleStore

    authority = build_run_grade_authority(_env(tmp_path, **env_extra), SqliteD1(_connect(tmp_path)))
    request = authority._request
    access, denied = await _member_access(request, user_id)
    if denied is not None:
        return ("refused", json.loads(denied.body)["error"]["code"])
    grade = await verified_member_grade(request, user_id, access)
    if not isinstance(grade, str):
        return ("refused", "member_grade_unavailable")
    return ("grade", grade)


async def _scheduled_decision(tmp_path: Path, user_id: str, env_extra: dict[str, str]):
    from app.claw_automation_run_grade import build_run_grade_authority
    from app.d1_sqlite import SqliteD1

    authority = build_run_grade_authority(_env(tmp_path, **env_extra), SqliteD1(_connect(tmp_path)))
    reason, decision, terminal = await authority.grade_for(user_id)
    if decision is not None:
        return ("grade", decision.grade)
    return ("refused", reason, terminal)


async def _four_member_cases(tmp_path: Path) -> list[tuple[str, str, str]]:
    """(행 없음, 승인, 대기, 정지) 회원을 만든다. 사용자 id 를 돌려준다."""
    import hashlib as _hash

    def _user(tag: str) -> str:
        return "usr_" + _hash.sha256(("google:sub_" + tag).encode()).hexdigest()[:32]

    connection = _connect(tmp_path)
    try:
        for tag in ("none", "approved", "pending", "suspended"):
            user = _user(tag)
            connection.execute(
                "INSERT INTO users (id, auth_provider, provider_subject, email, display_name,"
                " picture_url, created_at, updated_at) VALUES (?, 'google', ?, '', '', '',"
                " '2026-01-01T00:00:00.000Z', '2026-01-01T00:00:00.000Z')",
                (user, "sub_" + tag))
            if tag == "none":
                # 가입 트리거가 넣은 대기 행을 지워 회원 행이 정말 없는 회원을 만든다.
                connection.execute("DELETE FROM b66_memberships WHERE user_id=?", (user,))
            else:
                status = "approved" if tag == "approved" else tag
                approved_member(connection, user_id=user, tier="PLUS", status=status)
    finally:
        connection.close()
    return [("row_missing", _user("none")), ("approved", _user("approved")),
            ("pending", _user("pending")), ("suspended", _user("suspended"))]


@pytest.mark.parametrize("enforced", ["", "enabled"])
async def test_the_web_and_the_scheduled_run_decide_the_four_member_cases_the_same_way(
    tmp_path: Path, enforced: str,
):
    env_extra = {"B66_MEMBERSHIP_ENFORCED": enforced} if enforced else {}
    cases = await _four_member_cases(tmp_path)
    compared = {}
    for kind, user in cases:
        compared[kind] = {
            "web": await _web_decision(tmp_path, user, env_extra),
            "scheduled": await _scheduled_decision(tmp_path, user, env_extra),
        }
    if enforced == "enabled":
        # 게이트가 켜진 웹: 네 경우 모두 같은 답(등급 또는 거절)이다.
        assert compared == {
            "row_missing": {"web": ("refused", "membership_approval_required"),
                            "scheduled": ("refused", "owner_membership_not_approved", True)},
            "approved": {"web": ("grade", "plus"), "scheduled": ("grade", "plus")},
            "pending": {"web": ("refused", "membership_approval_required"),
                        "scheduled": ("refused", "owner_membership_not_approved", True)},
            "suspended": {"web": ("refused", "membership_approval_required"),
                          "scheduled": ("refused", "owner_membership_not_approved", True)},
        }
    else:
        # 게이트가 꺼진 배포(운영 호스트 값): 회원 행이 없는 Free 회원과 승인 회원은
        # 웹과 예약이 같은 등급으로 간다. 대기·정지는 웹의 등급 함수가 Free 로 접지만,
        # 예약은 실행하지 않고 끝낸다(요구한 더 엄격한 규칙).
        assert compared["row_missing"] == {
            "web": ("grade", "free"), "scheduled": ("grade", "free")}
        assert compared["approved"] == {
            "web": ("grade", "plus"), "scheduled": ("grade", "plus")}
        for kind in ("pending", "suspended"):
            assert compared[kind]["web"] == ("grade", "free")
            assert compared[kind]["scheduled"] == (
                "refused", "owner_membership_not_approved", True)


@pytest.mark.parametrize("enforced,expected", [(None, "free"), ("enabled", "refusal")])
async def test_a_free_member_without_a_membership_row_follows_the_webs_enforcement_value(
    tmp_path: Path, enforced: str | None, expected: str,
):
    await _seed(tmp_path, make_rule(rule_id=RULE_ID), tier="PLUS")
    connection = _connect(tmp_path)
    try:
        connection.execute("DELETE FROM b66_memberships WHERE user_id=?", (OWNER_USER,))
    finally:
        connection.close()
    adapter = _WireAdapter()
    env = _env(tmp_path, **({"B66_MEMBERSHIP_ENFORCED": enforced} if enforced else {}))
    caplog = logging.getLogger("app.local_scheduled_automation")

    outcome = await run_scheduled_automation_tick(
        env, now=NOW, adapter=adapter, identity_authority=_Identity(),
    )

    if expected == "free":
        assert (outcome.executed, outcome.skipped) == (1, 0)
        assert adapter.wire() == [(_run_id(RULE_ID, NOW), "free", REGISTRY_MODELS["free"])]
    else:
        assert (outcome.executed, outcome.skipped) == (0, 1)
        assert adapter.runner.requests == []
        assert [run.status for run in await _runs(tmp_path)] == [ClawScheduledRunStatus.FAILED]
