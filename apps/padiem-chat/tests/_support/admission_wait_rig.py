"""PC 차례 하나가 멀리 있는 두 서버(사용량, 로그인)를 기다리는 순서를 재는 도구.

Chat과 엔진은 서로 다른 프로세스다. 사용량 서버의 저장소, 엔진이 부르는 연결, 엔진의 DB, 신원 답을 기억하는 코드,
연결 클래스와 큐 대리인이 감싼 저장소가 실제 것이다. 두 서버는 늦게 답한다.
"""
from __future__ import annotations

import asyncio
import contextlib
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import time

from padiem_control_plane import CanonicalSubjectRef, SubjectType
from padiem_control_plane.auth_sessions import AuthSessionSnapshot

from _support import engine_over_loopback as loopback, queue_backed_command_store as stores
from app.identity_call_cache import CachedIdentityAuthority
from app.local_cpython import CurrentCanonicalSubjectResolver

_spec = importlib.util.spec_from_file_location(
    "admission_authority_rig", loopback.ENGINE / "tests" / "admission_authority_rig.py")
rig = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rig)
DELAY = rig.DELAY

_STUB, _REAL = "admission_adapter=Admission(),", "admission_adapter=rig.adapter_to(authority), **waits,"
_COMPOSE = '''
from tests import admission_authority_rig as rig
authority = rig.binding_to(int(%r))
waits = {}
try:
    from app.usage_receipt_outbox import UsageReceiptOutbox
    waits["usage_receipt_outbox"] = UsageReceiptOutbox.for_binding(rig.database_at(%r), authority)
except ImportError:
    pass
service = AdmissionBound'''


class SlowIdentity(loopback._Owner):
    """로그인 확인 서버의 대역. 물은 것과 물은 때를 남긴다."""

    def __init__(self):
        self.asked: list[tuple[str, float]] = []

    async def resolve_product_user_for_subject(self, **asked):
        self.asked.append(("member", time.time()))
        await asyncio.sleep(DELAY)
        return await super().resolve_product_user_for_subject(**asked)

    async def resolve_current_auth_session(self, *, product_id, product_user_id):
        self.asked.append(("session " + product_id, time.time()))
        await asyncio.sleep(DELAY)
        now = datetime.now(timezone.utc)
        return AuthSessionSnapshot(
            session_id="session.canonical.owner.1", product_id=product_id, tenant_id=stores.TENANT_WS,
            subject=CanonicalSubjectRef(subject_type=SubjectType.USER, subject_id=loopback.OWNER),
            issued_at=now - timedelta(minutes=1), expires_at=now + timedelta(hours=1))

    async def resolve_connector_owner_scope(self, *, session_id):
        self.asked.append(("scope", time.time()))
        await asyncio.sleep(DELAY)
        return await super().resolve_connector_owner_scope(session_id=session_id)


class Waiting(loopback.Turn):
    def __init__(self, monkeypatch, tmp_path, *, steps, allowed=True):
        super().__init__(monkeypatch, tmp_path, steps=steps)
        self._patch, self._path, self.allowed = monkeypatch, tmp_path / "engine.db", allowed
        self.identity = SlowIdentity()
        self.cached = CachedIdentityAuthority(self.identity)
        self.chat.state.control_plane_identity_authority = self.cached

    @contextlib.asynccontextmanager
    async def running(self):
        async with rig.Authority(allowed=self.allowed) as self.authority:
            source = loopback.ENGINE_PROCESS
            assert _STUB in source
            self._patch.setattr(loopback, "ENGINE_PROCESS", source.replace(_STUB, _REAL).replace(
                "\nservice = AdmissionBound", _COMPOSE % (str(self.authority.port), str(self._path)), 1))
            async with super().running():
                bridge = self.chat.state.orchestration_bridge
                bridge._canonical_subject_resolver = CurrentCanonicalSubjectResolver(self.cached)
                # 차례 앞의 로그인 확인이 이미 물어 둔 것들. 여기서 재는 구간의 앞이다.
                await asyncio.gather(*(self.cached.resolve_current_auth_session(
                    product_id=product, product_user_id=loopback.OWNER) for product in ("b62", "b54-padiem-claw")))
                await self.cached.resolve_connector_owner_scope(session_id="session.canonical.owner.1")
                self.identity.asked.clear()
                yield

    async def timed(self, **asked):
        """(답, 걸린 때의 표). 표의 시각은 차례가 시작된 때부터 센 초다."""
        begun = time.time()
        try:
            answer = await self.ask(**asked)
        except Exception as refused:
            answer = refused
        ended = time.time()
        await asyncio.sleep(2.5 * DELAY)
        rows = [(method, arrived - begun, answered - begun) for method, arrived, answered in self.authority.calls]
        rows += [(name, at - begun, at - begun + DELAY) for name, at in self.identity.asked]
        rows.append(("answer", 0.0, ended - begun))
        print("WAIT " + json.dumps([(name, round(start, 2), round(end, 2)) for name, start, end in sorted(
            rows, key=lambda row: row[1:])]))
        return answer, {name: (start, end) for name, start, end in rows}


__all__ = ["DELAY", "Waiting"]
