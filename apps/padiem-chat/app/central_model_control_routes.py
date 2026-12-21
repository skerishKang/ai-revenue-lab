"""#4428 CENTRAL model management S0: truthful catalog and bounded policy preview.

Global admin authority must be injected by the trusted host. The B66 product
admin is NOT a central administrator. No write, key management, dispatch,
provider fallback, or durable policy changes are implemented in this slice.
"""
from __future__ import annotations

import logging

import inspect
import json
import re
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse

import padiem_ai_core.tier_limits as tier_limits

from .auth_routes import auth_ready, current_user_id
from .bounded_request_body import RequestBodyTooLarge, read_bounded_request_body
from .member_grade_access import GRADES

_NO_STORE = {
    "Cache-Control": "private, no-store, max-age=0",
    "Pragma": "no-cache",
    "X-Content-Type-Options": "nosniff",
}
_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}\Z")
PRODUCTS = ("central", "chat", "claw", "b66", "b14-router")
TIERS = ("FREE", "PLUS", "PRO", "MAX")
ACTIONS = ("allow", "block", "inherit")


from .platform_admin_authority import platform_authority_for
from .platform_admin_roles import ROLE_VIEW_ONLY
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse(
        {"ok": False, "error": {"code": code}},
        status_code=status, headers=_NO_STORE,
    )


async def _central_admin(request: Request) -> JSONResponse | None:
    # Global admins are independently authorized. Never infer this role from
    # email text, a B66 membership/admin role, a browser flag or query params.
    owner = current_user_id(request) if auth_ready(request) else None
    if not owner:
        return _error(401, "authentication_required")
    authority = getattr(request.app.state, "central_model_admin_authorizer", None)
    verify = getattr(authority, "is_global_model_admin", None)
    if not callable(verify):
        return _error(503, "central_admin_not_configured")
    try:
        result = verify(user_id=owner)
        is_admin = await result if inspect.isawaitable(result) else result
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="central_model_control_routes", stage="central_admin", exc=exc)
        return _error(503, "central_admin_authority_unavailable")
    if is_admin is not True:
        # #9555 0단계: 저장된 보기 전용 관리자는 읽기만 연다. 판정은 하나의 저장된
        # 역할에서만 나오고, 실패는 곧바로 거절이다(기존 계정·기존 권한은 그대로).
        try:
            stored = await platform_authority_for(request).stored_role_for(owner)
        except Exception:
            stored = None
        if stored != ROLE_VIEW_ONLY:
            return _error(403, "global_model_admin_forbidden")
        if request.method != "GET":
            return _error(403, "view_only_admin_forbidden")
        # #9555: 보기 전용 세션의 읽기 응답은 개인 식별 값을 서버에서 가린다.
        # 표식은 이 문을 통과한 요청에만 세워져 응답 만들기가 한 번 더 역할을
        # 묻지 않는다. 총관리자 경로는 표식 없이 원본을 내보낸다.
        # Per-request scope only: request.state's backing dict is not
        # guaranteed request-private across Starlette deployments, and a
        # leaked flag would mask names for SUPER_ADMIN/ADMIN too.
        request.scope["admin_view_only"] = True
    request.state.catalog_limits = tier_limits.limits_for_admin(is_admin)
    return None


def _fits(rows, limit):
    return isinstance(rows, list) and (limit is None or len(rows) <= limit)


def _catalog_limits(request):
    return getattr(request.state, "catalog_limits", tier_limits.MEMBER_LIMITS)


async def _catalog(request: Request) -> list[dict[str, str]] | None:
    resolver = getattr(request.app.state, "b14_model_choice_resolver", None)
    list_fn = getattr(resolver, "list_selectable_models", None)
    if not callable(list_fn):
        return None
    try:
        result = list_fn()
        rows = await result if inspect.isawaitable(result) else result
        if not _fits(rows, _catalog_limits(request).catalog_models):
            return None
        found: set[str] = set()
        safe: list[dict[str, str]] = []
        for row in rows:
            if not isinstance(row, dict):
                return None
            model_id, name = row.get("model_id"), row.get("name")
            if (
                not isinstance(model_id, str) or _MODEL_ID.fullmatch(model_id) is None
                or model_id in found or not isinstance(name, str)
                or not (0 < len(name) <= 100)
                or any(ord(c) < 32 or ord(c) == 127 for c in name)
            ):
                return None
            found.add(model_id)
            safe.append({"model_id": model_id, "name": name})
        return sorted(safe, key=lambda item: item["model_id"])
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="central_model_control_routes", stage="catalog", exc=exc)
        return None


def registered_model_visibility(row: dict[str, Any]) -> dict[str, Any]:
    """Explicit registration visibility travels only through the admin catalog."""
    if "visible_tiers" not in row and "default_candidate" not in row:
        return {}
    tiers = row.get("visible_tiers")
    if (not isinstance(tiers, list) or not tiers
            or any(not isinstance(tier, str) or tier not in (*GRADES, "admin") for tier in tiers)
            or len(set(tiers)) != len(tiers) or type(row.get("default_candidate")) is not bool):
        raise ValueError("invalid model visibility")
    return {"visible_tiers": list(tiers), "default_candidate": row["default_candidate"]}


async def _registered_catalog(request: Request) -> list[dict[str, Any]] | None:
    """Trusted B14 complete registration metadata; unavailable is never zero."""
    resolver = getattr(request.app.state, "b14_model_choice_resolver", None)
    read = getattr(resolver, "list_registered_models", None)
    if not callable(read):
        return None
    try:
        result = read()
        rows = await result if inspect.isawaitable(result) else result
        if not _fits(rows, _catalog_limits(request).catalog_models):
            return None
        safe: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in rows:
            if not isinstance(row, dict):
                return None
            mid, name, pid = row.get("model_id"), row.get("name"), row.get("provider_id")
            enabled, excluded = row.get("b14_enabled"), row.get("owner_excluded")
            tags = row.get("capabilities")
            if (
                not isinstance(mid, str) or _MODEL_ID.fullmatch(mid) is None
                or mid in seen or not isinstance(pid, str) or _MODEL_ID.fullmatch(pid) is None
                or not mid.startswith(pid + "/")
                or not isinstance(name, str) or not (0 < len(name) <= 100)
                or any(ord(c) < 32 or ord(c) == 127 for c in name)
                or type(enabled) is not bool or type(excluded) is not bool
                or not isinstance(tags, list) or len(tags) > 32
                or any(not isinstance(t, str) or _MODEL_ID.fullmatch(t) is None for t in tags)
            ):
                return None
            seen.add(mid)
            safe.append({
                "model_id": mid, "name": name, "provider_id": pid,
                "b14_enabled": enabled, "owner_excluded": excluded,
                "capabilities": sorted(set(tags)),
                **registered_model_visibility(row),
            })
        return sorted(safe, key=lambda row: row["model_id"])
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="central_model_control_routes", stage="registered_catalog", exc=exc)
        return None


async def central_model_admin_me(request: Request) -> JSONResponse:
    denied = await _central_admin(request)
    if denied is not None:
        return denied
    key = getattr(request.app.state, "central_model_policy_write_key", None)
    write_ready = (isinstance(key, bytes)
                   and callable(getattr(getattr(request.app.state, "central_model_policy_store", None), "commit", None)))
    route_store = getattr(request.app.state, "central_model_route_store", None)
    route_write_ready = (
        isinstance(key, bytes) and len(key) >= 32
        and callable(getattr(route_store, "commit", None))
        and callable(getattr(route_store, "snapshot", None))
    )
    return JSONResponse(
        {"ok": True, "admin": True, "write_enabled": write_ready,
         "routes_write_enabled": route_write_ready,
         "authority": "platform_admin"},
        headers=_NO_STORE,
    )


async def central_model_admin_snapshot(request: Request) -> JSONResponse:
    denied = await _central_admin(request)
    if denied is not None:
        return denied
    if request.query_params:
        return _error(400, "unexpected_query")
    models = await _catalog(request)
    if models is None:
        return _error(503, "b14_catalog_unavailable")
    registered_models = await _registered_catalog(request)
    # A B14 inventory read is independent from B66's customer-selectable
    # subset; if unavailable, report UNKNOWN, never invent 0 registrations.
    if registered_models is not None:
        registered_ids = {row["model_id"] for row in registered_models}
        registered_by_id = {row["model_id"]: row for row in registered_models}
        if any(
            row["model_id"] not in registered_ids
            or not registered_by_id[row["model_id"]]["b14_enabled"]
            or registered_by_id[row["model_id"]]["owner_excluded"]
            for row in models
        ):
            registered_models = None

    # This is B14's owner-allowed/live-ready *selectable subset*, not the
    # complete B14 registration inventory. Report provenance honestly.
    products: dict[str, dict[str, Any]] = {
        "central": {"status": "not_wired", "source": "central_entitlements"},
        "chat": {"status": "not_wired", "source": "product_tier_routes"},
        "claw": {"status": "not_wired", "source": "b14_model_choice_resolver"},
        "b14-router": {"status": "not_wired", "source": "b14_external_router"},
        "b66": {"status": "unavailable", "source": "b66_membership_d1"},
    }
    central_store = getattr(request.app.state, "central_model_policy_store", None)
    central_snapshot_fn = getattr(central_store, "snapshot", None)
    if callable(central_snapshot_fn):
        try:
            central_snapshot = central_snapshot_fn("padiem-global")
            policy = (await central_snapshot if inspect.isawaitable(central_snapshot)
                      else central_snapshot)
            from padiem_control_plane.model_assignment_policy import ModelPolicySnapshot
            if isinstance(policy, ModelPolicySnapshot) and policy.workspace_id == "padiem-global":
                products["central"] = {
                    "status": "stored_only", "source": "central_model_policy_d1",
                    "revision": policy.revision, "rule_count": len(policy.rules),
                    "runtime_enforced": False, "write_enabled": False,
                    "rules": [rule.public() for rule in policy.rules],
                }
        except Exception:
            products["central"] = {
                "status": "unavailable", "source": "central_model_policy_d1",
                "runtime_enforced": False, "write_enabled": False,
            }

    store = getattr(request.app.state, "b66_member_admin_store", None)
    read_policy = getattr(store, "model_policy", None)
    if callable(read_policy):
        try:
            value = read_policy()
            raw = await value if inspect.isawaitable(value) else value
            if isinstance(raw, dict):
                revision = raw.get("revision")
                tiers = raw.get("tiers")
                disabled = raw.get("disabled_models")
                active = raw.get("active")
                # D1 is a trusted but independent product policy source.
                if (
                    type(revision) is int and revision >= 0
                    and type(active) is bool
                    and isinstance(tiers, dict) and set(tiers) == set(TIERS)
                    and all(_fits(tiers[t], _catalog_limits(request).catalog_models) and
                            all(isinstance(mid, str) and _MODEL_ID.fullmatch(mid)
                                for mid in tiers[t]) for t in TIERS)
                    and _fits(disabled, _catalog_limits(request).catalog_models)
                    and all(isinstance(mid, str) and _MODEL_ID.fullmatch(mid)
                            for mid in disabled)
                ):
                    products["b66"] = {
                        "status": "connected", "source": "b66_membership_d1",
                        "revision": revision, "active": active,
                        "tiers": {tier: sorted(set(tiers[tier])) for tier in TIERS},
                        "disabled_models": sorted(set(disabled)),
                    }
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="central_model_control_routes", stage="admin_snapshot", exc=exc)

    write_ready = (isinstance(getattr(request.app.state, "central_model_policy_write_key", None), bytes)
                   and products["central"]["status"] == "stored_only"
                   and callable(getattr(central_store, "commit", None)))
    products["central"]["write_enabled"] = write_ready

    # #4428: per-grade routes are the only central policy read at dispatch.
    # Their absence is reported as unavailable, never as an empty success.
    route_store = getattr(request.app.state, "central_model_route_store", None)
    route_read = getattr(route_store, "snapshot", None)
    routes: dict[str, Any] = {"status": "not_wired", "runtime_enforced": False}
    if callable(route_read):
        try:
            from padiem_control_plane.model_tier_routes import TierRouteSnapshot
            value = route_read("padiem-global")
            snapshot = (await value if inspect.isawaitable(value) else value)
            if isinstance(snapshot, TierRouteSnapshot):
                routes = {
                    "status": "connected", "source": "central_model_route_d1",
                    "revision": snapshot.revision,
                    "runtime_enforced": True,
                    "routes": [row.public() for row in snapshot.routes],
                }
                for product in ("chat", "claw"):
                    products[product] = {
                        "status": "connected", "source": "central_model_route_d1",
                        "revision": snapshot.revision, "runtime_enforced": True,
                    }
                products["b66"]["route_runtime_enforced"] = True
            else:
                routes = {"status": "unavailable", "runtime_enforced": False}
        except Exception:
            # Migration 050 may not be applied yet; runtime keeps the static
            # product contract and the operator sees an unavailable ledger.
            routes = {"status": "unavailable", "runtime_enforced": False,
                      "reason": "central_model_route_migration_or_store_unavailable"}
    return JSONResponse({
        "ok": True, "mode": "stored_only" if write_ready else "read_only",
        "write_enabled": write_ready, "policy_apply_enabled": False,
        "b14": {
            "scope": "registered_b14_and_owner_allowed_live_subset" if registered_models is not None else "owner_allowed_live_ready",
            "complete_registration_inventory": registered_models is not None,
            "registered_count_known": registered_models is not None,
            "registered_models": registered_models,
            "registered_count": len(registered_models) if registered_models is not None else None,
            "enabled_count": sum(1 for row in registered_models if row["b14_enabled"]) if registered_models is not None else None,
            "inventory_status": "connected" if registered_models is not None else "unavailable",
            "models": models,
        },
        "products": products,
        "routes": routes,
        "routes_runtime_enforced": routes.get("runtime_enforced") is True,
        "tiers": list(TIERS),
        "product_ids": list(PRODUCTS),
        "flow": ["central_control_plane", "product_policy", "b14_model_dispatch"],
    }, headers=_NO_STORE)


async def central_model_admin_preview(request: Request) -> JSONResponse:
    """Server-validated change plan. PREVIEW ONLY — deliberately zero writes."""
    denied = await _central_admin(request)
    if denied is not None:
        return denied
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        return _error(415, "json_required")
    try:
        raw = await read_bounded_request_body(request, max_bytes=8192)
        data = json.loads(raw)
    except (RequestBodyTooLarge, UnicodeDecodeError, ValueError, TypeError):
        return _error(400, "invalid_preview_request")
    if not isinstance(data, dict) or set(data) != {"model_id", "targets"}:
        return _error(400, "invalid_preview_fields")
    model_id, targets = data["model_id"], data["targets"]
    if not isinstance(model_id, str) or _MODEL_ID.fullmatch(model_id) is None:
        return _error(400, "invalid_model_id")
    if not targets or not _fits(targets, _catalog_limits(request).preview_targets):
        return _error(400, "invalid_preview_targets")
    unique: set[tuple[str, str]] = set()
    for target in targets:
        if not isinstance(target, dict) or set(target) != {"product_id", "tier", "action"}:
            return _error(400, "invalid_preview_target")
        product, tier, action = (
            target["product_id"], target["tier"], target["action"]
        )
        if (
            product not in PRODUCTS or tier not in TIERS or action not in ACTIONS
            or not all(isinstance(x, str) for x in (product, tier, action))
            or (product, tier) in unique
        ):
            return _error(400, "invalid_preview_target")
        unique.add((product, tier))
    models = await _catalog(request)
    if models is None:
        return _error(503, "b14_catalog_unavailable")
    if model_id not in {m["model_id"] for m in models}:
        return _error(422, "model_not_live_ready")
    return JSONResponse({
        "ok": True, "mode": "preview_only", "applied": False,
        "persisted": False, "dispatch_authorized": False,
        "model_id": model_id,
        "targets": targets,
        "limitations": [
            "central_global_rbac_write_not_composed",
            "product_policy_persistence_not_wired",
            "b14_registry_mutation_not_performed",
            "no_product_dispatch_changed",
        ],
    }, headers=_NO_STORE)
