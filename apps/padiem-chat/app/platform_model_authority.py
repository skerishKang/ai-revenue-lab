"""#5483 one server authority for the administrator model entitlement.

The administrator hub and the model tier ceiling were judged by two different
authorities. The hub reads the integrated platform role (#5118), while the
model ceiling read only the B66 member-admin store. An account the server
already proves to be a platform administrator therefore saw the administrator
menu while the model picker still reported the ordinary member grade, so every
paid tier was presented as an upgrade and the account could not use the
highest model it was entitled to.

This module reuses the existing platform authority instead of adding a new
role, table, email allowlist or session claim:

* the stored platform role (ADMIN/SUPER_ADMIN) and the existing trusted
  central-model-admin binding are read exactly as the administrator hub reads
  them;
* the existing verified operator account keeps the model administrator
  entitlement it already had.

Fail-closed: a missing binding, an unreadable role table or an exception
never becomes a paid model entitlement. The result is derived only from
server state, never from a browser flag, a tier, a username or a client-sent
email.
"""
from __future__ import annotations

import logging

from .platform_admin_authority import platform_authority_for
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)


async def is_model_admin(request, user_id: str) -> bool:
    """Whether the signed account holds administrator model entitlement.

    The union of the integrated platform administrator role and the existing
    verified operator account. Customer-data authority stays separate and is
    never derived from this result.

    #9565 2단계: 같은 요청 안에서는 한 번만 판정해 메모한다. UI 제한과 등급
    판정이 한 요청에서 같은 확인을 두 번 부르던 중복을 없앤다. 메모는 요청
    객체에만 붙으므로 다음 요청에서는 다시 판정한다.
    """
    if not isinstance(user_id, str) or not user_id:
        return False
    memo = _admin_memo_for(request)
    if memo is not None and user_id in memo:
        return memo[user_id]
    result = await _is_model_admin_fresh(request, user_id)
    if memo is not None:
        memo[user_id] = result
    return result


def _admin_memo_for(request):
    state = getattr(request, "state", None)
    if state is None:
        return None
    memo = getattr(state, "_padiem_is_model_admin_memo", None)
    if memo is None:
        memo = {}
        try:
            setattr(state, "_padiem_is_model_admin_memo", memo)
        except Exception as exc:  # noqa: BLE001 - 메모를 못 붙이면 매번 새로 판정한다
            log_swallowed_failure(
                _LOG, event="platform_model_authority", stage="admin_memo_for", exc=exc)
            return None
    return memo if isinstance(memo, dict) else None


async def _is_model_admin_fresh(request, user_id: str) -> bool:
    try:
        authority = platform_authority_for(request)
        if await authority.is_global_model_admin(user_id=user_id):
            return True
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="platform_model_authority", stage="is_model_admin_fresh", exc=exc)
        return False
    store = getattr(request.app.state, "b66_member_admin_store", None)
    verify = getattr(store, "is_google_admin", None) if store is not None else None
    if not callable(verify):
        return False
    try:
        return await verify(user_id) is True
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="platform_model_authority",
            stage="is_model_admin_fresh_store", exc=exc)
        return False
