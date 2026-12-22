"""예약 실행 한 건의 등급: 웹에서 질문한 회원의 등급을 정하는 그 함수를 그대로 쓴다.

예약 주인의 지금 회원 정보로 실행할 때마다 정한다. 예약을 만들 때의 등급을 저장해
쓰지 않으므로, 등급이 바뀐 주인의 다음 실행은 바뀐 등급으로 간다.

판정은 새로 만들지 않는다. 웹이 쓰는 두 함수를 그대로 부른다.

* ``b66_quote_routes._member_access`` — 승인·이용 상태 게이트. 웹 앱이 쓰는
  ``b66_membership_enforced`` 값도 웹과 같은 방법으로 읽는다: Worker 는 같은 이름의
  바인딩이 ``enabled`` 일 때 켜고, CPython 호스트는 그 바인딩이 없어 꺼짐이다
  (``app_factory`` 기본값과 같다);
* ``member_grade_access.verified_member_grade`` — 회원 등급 판정(관리자 계정은
  웹과 같이 ``max`` 로 간다).

게이트가 꺼진 배포에서도 정지·대기 회원은 예약을 실행하지 않는다. 웹에서 그 회원을
따로 막는 길은 없으므로, 게이트가 읽는 그 회원 기록(``runtime_access``)을 그대로 읽어
상태가 ``approved`` 가 아닌 회원을 거절한다. 회원 행이 아예 없는 회원은 웹과 같이
Free 로 간다.

등급 -> 전송 프로필/모델은 틱이 이미 쓰던 등급별 라우트 해석을 등급만 바꿔 쓴다:
``central_model_route_runtime.resolve_claw_tier_model_from_stores`` 와 저장된 등급
순서(``tier_order_runtime``). 저장된 순서가 없거나 읽지 못했으면 그 등급의 등록부
순서가 그대로 쓰인다.

이 모듈은 예약을 실행하지 않는다: 등급을 정하고, 정할 수 없으면 이유 코드만 남긴다.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Mapping

from padiem_control_plane.product_tier_routes import ProductTierLabel

from . import tier_order_runtime
from .b66_quote_routes import _member_access
from .central_model_route_runtime import resolve_claw_tier_model_from_stores
from .member_grade_access import verified_member_grade
from .swallowed_failure_log import log_swallowed_failure
from .worker_config import binding_value

_LOG = logging.getLogger(__name__)

#: 등급 -> 전송 프로필. 웹 Claw 레인의 TIER_TRANSPORT_LABEL_BY_ID 와 같은 표다.
_GRADE_PRODUCT_TIER = {
    "free": ProductTierLabel.FREE,
    "plus": ProductTierLabel.PLUS,
    "pro": ProductTierLabel.PRO,
    "max": ProductTierLabel.MAX,
}

#: 거절 이유 코드. 로그에 남는 고정 문자열이며 계정·등급 값이 아니다.
REFUSAL_NOT_APPROVED = "owner_membership_not_approved"
REFUSAL_GRADE_UNREADABLE = "owner_grade_unavailable"
REFUSAL_ROUTE_UNAVAILABLE = "owner_grade_route_unavailable"

_APPROVAL_REQUIRED_CODE = "membership_approval_required"

#: 회원 기록을 읽지 못했다는 표식(회원 행이 없다는 것과 구분한다).
_UNREADABLE = object()

#: 웹 앱이 이 값을 켜는 바인딩 이름과 값(worker.py 와 같은 규칙).
MEMBERSHIP_ENFORCED_ENV = "B66_MEMBERSHIP_ENFORCED"
MEMBERSHIP_ENFORCED_VALUE = "enabled"


@dataclass(frozen=True, slots=True)
class OwnerRunGrade:
    """이 실행 하나에 실을 등급과 그 등급의 모델."""

    grade: str
    product_tier: ProductTierLabel
    central_route_model_id: str | None


@dataclass(frozen=True, slots=True)
class OwnerRunGradeRefusal:
    """이 실행을 시작하지 않는 이유.

    ``terminal`` 이면 이 실행은 다시 시도하지 않고 끝난 상태로 기록한다(승인 없음·
    정지). 아니면 잠깐 읽지 못한 것이라 그 실행을 PENDING 으로 두고 다음 분에 다시 한다.
    """

    reason: str
    terminal: bool = False


def _denial_code(response: Any) -> str:
    body = getattr(response, "body", None)
    if not isinstance(body, (bytes, bytearray)):
        return ""
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return ""
    error = payload.get("error") if isinstance(payload, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, str) else ""


class ScheduledRunGradeAuthority:
    """예약 한 건을 시작하기 전에 그 주인의 등급을 웹과 같은 함수로 정한다."""

    def __init__(self, request: Any, *, route_store: Any, policy_store: Any) -> None:
        self._request = request
        self._route_store = route_store
        self._policy_store = policy_store
        #: 실행 id -> 거절 이유. 틱이 실패한 규칙의 이유를 그 규칙에만 붙이는 데 쓴다.
        self.refusals: dict[str, str] = {}

    async def __call__(self, *, run: Any, owner: Any) -> OwnerRunGrade | OwnerRunGradeRefusal:
        reason, decision, terminal = await self.grade_for(owner.product_user_id)
        if decision is None:
            run_id = getattr(run, "run_id", None)
            if isinstance(run_id, str) and run_id:
                self.refusals[run_id] = reason
            return OwnerRunGradeRefusal(reason, terminal=terminal)
        return decision

    async def grade_for(self, user_id: str) -> tuple[str | None, OwnerRunGrade | None, bool]:
        """(거절 이유, 실행 등급, 다시 시도하지 않을 거절인지)."""
        try:
            access, denied = await _member_access(self._request, user_id)
        except Exception as exc:  # noqa: BLE001 - 읽지 못한 등급으로 실행하지 않는다
            log_swallowed_failure(
                _LOG, event="claw_automation_run_grade", stage="member_access", exc=exc)
            return REFUSAL_GRADE_UNREADABLE, None, False
        if denied is not None:
            code = _denial_code(denied)
            if code == _APPROVAL_REQUIRED_CODE:
                return REFUSAL_NOT_APPROVED, None, True
            return REFUSAL_GRADE_UNREADABLE, None, False
        if access is None:
            # 웹 게이트가 꺼진 배포: 게이트가 켜졌을 때 읽는 그 회원 기록을 그대로
            # 읽어, 정지·대기 회원은 어느 쪽이든 실행하지 않는다. 행이 없으면 None.
            access = await self._member_record(user_id)
            if access is _UNREADABLE:
                return REFUSAL_GRADE_UNREADABLE, None, False
        if isinstance(access, dict) and access.get("status") != "approved":
            return REFUSAL_NOT_APPROVED, None, True
        try:
            grade = await verified_member_grade(self._request, user_id, access)
        except Exception as exc:  # noqa: BLE001 - 읽지 못한 등급으로 실행하지 않는다
            log_swallowed_failure(
                _LOG, event="claw_automation_run_grade", stage="member_grade", exc=exc)
            return REFUSAL_GRADE_UNREADABLE, None, False
        if not isinstance(grade, str) or grade not in _GRADE_PRODUCT_TIER:
            # verified_member_grade 는 읽기 실패에 503 응답을 돌려준다.
            return REFUSAL_GRADE_UNREADABLE, None, False
        try:
            resolution = await resolve_claw_tier_model_from_stores(
                self._route_store, self._policy_store, grade,
            )
        except Exception as exc:  # noqa: BLE001 - 등급 라우트를 읽지 못하면 시작하지 않는다
            log_swallowed_failure(
                _LOG, event="claw_automation_run_grade", stage="tier_route", exc=exc)
            return REFUSAL_ROUTE_UNAVAILABLE, None, False
        if not resolution.ok:
            return REFUSAL_ROUTE_UNAVAILABLE, None, False
        # 지금 틱의 규칙 그대로다: 중앙 라우트가 있으면 그 모델, 없고 저장된 순서가
        # 있으면 그 등급 순서의 첫 모델, 둘 다 없으면 None(그 등급의 등록부 순서).
        model_id = resolution.model_id if resolution.source == "central" else None
        if model_id is None and tier_order_runtime.cached_primary(grade) is not None:
            model_id = resolution.model_id
        return None, OwnerRunGrade(
            grade=grade, product_tier=_GRADE_PRODUCT_TIER[grade],
            central_route_model_id=model_id,
        ), False

    async def _member_record(self, user_id: str):
        """게이트가 켜졌을 때 읽는 그 회원 기록. 읽지 못하면 _UNREADABLE."""
        store = getattr(self._request.app.state, "b66_member_admin_store", None)
        read = getattr(store, "runtime_access", None)
        if not callable(read):
            return _UNREADABLE
        try:
            return await read(user_id)
        except Exception as exc:  # noqa: BLE001 - 읽지 못한 회원 기록으로 실행하지 않는다
            log_swallowed_failure(
                _LOG, event="claw_automation_run_grade", stage="member_record", exc=exc)
            return _UNREADABLE


def build_run_grade_authority(env: Mapping[str, Any], db: Any) -> ScheduledRunGradeAuthority:
    """호스트가 앱에 붙이는 것과 같은 권위로 등급 판정자를 조립한다.

    저장소·권위를 만들지 못하면 예외가 그대로 올라간다: 틱은 그때 모든 예약을
    거절하고 이유를 남긴다(등급을 모르는 채로 실행하지 않는다).
    """
    from .b66_member_admin import D1B66MemberAdminStore
    from .central_model_admin_identity import D1CentralModelAdminAuthorizer
    from .central_model_policy_d1 import D1CentralModelPolicyStore
    from .central_model_route_d1 import D1CentralModelRouteStore
    from .padiem_super_admin_bootstrap import resolve_super_admin_bootstrap
    from .platform_admin_authority import PlatformAdminAuthority
    from .platform_admin_roles import D1PlatformAdminRoleStore

    b66_email, central_email = resolve_super_admin_bootstrap(
        shared=binding_value(env, "PADIEM_SUPER_ADMIN_GOOGLE_EMAIL"),
        legacy_b66=binding_value(env, "B66_ADMIN_GOOGLE_EMAIL"),
        legacy_central=binding_value(env, "PADIEM_CENTRAL_MODEL_ADMIN_GOOGLE_EMAIL"),
    )
    member_store = D1B66MemberAdminStore(db, admin_email=b66_email)
    legacy = (D1CentralModelAdminAuthorizer(db, verified_owner_email=central_email)
              if central_email else None)
    role_store = D1PlatformAdminRoleStore(db)
    authority = PlatformAdminAuthority(
        role_store=role_store, legacy_model_admin=legacy, legacy_b66_admin=member_store,
    )
    state = SimpleNamespace(
        b66_member_admin_store=member_store,
        # 웹 앱과 같은 값을 같은 방법으로 읽는다: Worker 는 이 바인딩이 enabled 일
        # 때만 켜고(worker.py), CPython 호스트는 이 바인딩이 없어 꺼짐이다
        # (app_factory 기본값과 같다). 예약만 따로 켜지 않는다.
        b66_membership_enforced=(
            binding_value(env, MEMBERSHIP_ENFORCED_ENV) == MEMBERSHIP_ENFORCED_VALUE
        ),
        b66_global_model_switch_enforced=False,
        platform_admin_role_store=role_store,
        platform_admin_authority=authority,
        central_model_admin_authorizer=authority,
    )
    request = SimpleNamespace(
        app=SimpleNamespace(state=state), state=SimpleNamespace(), cookies={},
    )
    return ScheduledRunGradeAuthority(
        request,
        route_store=D1CentralModelRouteStore(db),
        policy_store=D1CentralModelPolicyStore(db),
    )


__all__ = [
    "MEMBERSHIP_ENFORCED_ENV",
    "MEMBERSHIP_ENFORCED_VALUE",
    "OwnerRunGrade",
    "OwnerRunGradeRefusal",
    "REFUSAL_GRADE_UNREADABLE",
    "REFUSAL_NOT_APPROVED",
    "REFUSAL_ROUTE_UNAVAILABLE",
    "ScheduledRunGradeAuthority",
    "build_run_grade_authority",
]
