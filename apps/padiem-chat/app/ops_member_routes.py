"""#8035 ②: the members tab routes — administrator-only, reusing the same
`_central_admin` guard every other admin surface uses. Opening a member's
detail leaves an audit row (who·when·which member); normal members and
guests have neither the screen nor the API (the guest `/api/*` contract).
"""
from __future__ import annotations

import logging


from starlette.responses import JSONResponse

from .auth_routes import auth_ready, current_user_id
from .central_model_control_routes import _central_admin
from .ops_member_store import MemberMissing, OpsMemberUnavailable
from .view_only_privacy import view_only_masked
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

_NO_STORE = {'Cache-Control': 'private, no-store, max-age=0', 'Pragma': 'no-cache',
             'X-Content-Type-Options': 'nosniff'}


def _response(payload, status=200):
    return JSONResponse(payload, status_code=status, headers=dict(_NO_STORE))


def _error(code, status):
    return _response({'ok': False, 'error': {'code': code}}, status)


def _store(request):
    return getattr(request.app.state, 'ops_member_store', None)


def _audit_store(request):
    return getattr(request.app.state, 'ops_audit_store', None)


def _actor(request):
    return current_user_id(request) if auth_ready(request) else None


async def admin_members(request):
    denied = await _central_admin(request)
    if denied is not None:
        return denied
    store = _store(request)
    if store is None:
        return _error('ops_member_unavailable', 503)
    query = request.query_params.get('query', '')
    cursor = request.query_params.get('cursor') or None
    if len(request.query_params) - (1 if query else 0) - (1 if cursor else 0) > 0:
        return _error('ops_member_invalid_request', 400)
    try:
        members, next_cursor = await store.list_members(query=query, cursor=cursor)
    except MemberMissing:
        return _error('ops_member_invalid_request', 400)
    except OpsMemberUnavailable:
        return _error('ops_member_unavailable', 503)
    return _response(view_only_masked(
        request, {'ok': True, 'members': members, 'next_cursor': next_cursor}))


async def _queue_pc_link_count(request, user_id):
    """회원의 PC 연결 수를 원본(큐)에서 센다. 셀 수 없으면 None = 확인 실패."""
    pairing = getattr(request.app.state, 'pc_device_pairing_store', None)
    lister = getattr(pairing, 'list_links', None)
    if not callable(lister):
        return None
    try:
        links = await lister(user_id=user_id)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="ops_member_routes", stage="member_pc_link_count", exc=exc)
        return None
    if not isinstance(links, list):
        return None
    # 예전 셈(state='active')과 같다: 일시중지도 active 행이고, 바뀐(replaced) 행은 아니다.
    return sum(1 for link in links
               if isinstance(link, dict) and link.get('state') in ('active', 'paused'))


async def admin_member_detail(request):
    denied = await _central_admin(request)
    if denied is not None:
        return denied
    store = _store(request)
    if store is None:
        return _error('ops_member_unavailable', 503)
    user_id = request.path_params.get('member_id', '')
    try:
        member = await store.get_member(user_id)
    except MemberMissing:
        return _error('ops_member_not_found', 404)
    except OpsMemberUnavailable:
        return _error('ops_member_unavailable', 503)
    if member.get('pc_link_count') is None:
        member['pc_link_count'] = await _queue_pc_link_count(request, user_id)
    actor = _actor(request)
    audit = _audit_store(request)
    if audit is not None and actor:
        # Opening a member's detail is a read an audit row must remember.
        await audit.append(actor_user_id=actor, action='member_detail_view',
                           target_type='member', target_id=user_id)
    return _response(view_only_masked(request, {'ok': True, 'member': member}))


async def admin_ops_audit(request):
    denied = await _central_admin(request)
    if denied is not None:
        return denied
    audit = _audit_store(request)
    if audit is None:
        return _error('ops_audit_unavailable', 503)
    try:
        rows = await audit.list_recent(limit=20)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="ops_member_routes",
            stage="admin_ops_audit", exc=exc)
        return _error('ops_audit_unavailable', 503)
    members = _store(request)
    for row in rows:
        actor = row.get('actor_user_id')
        label = None
        if actor and members is not None:
            try:
                member = await members.get_member(actor)
                label = member.get('display_name') if isinstance(member, dict) else None
                if not label and isinstance(member, dict) and member.get('email'):
                    label = str(member['email']).split('@', 1)[0]
            except Exception:
                label = None
        row['actor_label'] = label or '확인 불가'
    # #9555: 보기 전용 세션의 감사 기록은 행위자의 이메일·이름을 가려 내보낸다.
    # 사용자 식별자는 화면 연결에 쓰이므로 그대로 둔다.
    return _response(view_only_masked(request, {'ok': True, 'audit': rows}))


def register_ops_member_routes(routes: list) -> None:
    from starlette.routing import Route
    routes.extend([
        Route('/api/admin/members', admin_members, methods=['GET']),
        Route('/api/admin/members/{member_id}', admin_member_detail, methods=['GET']),
        Route('/api/admin/ops-audit', admin_ops_audit, methods=['GET']),
    ])
