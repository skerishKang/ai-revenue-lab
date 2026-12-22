"""Conversation options from the signed B14 catalog and the verified grade."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from starlette.responses import JSONResponse

from padiem_ai_core.conversation_bounds import (
    CONVERSATION_GRADES,
    ConversationTurnOptions,
    input_length,
    input_too_long_message,
    model_selection_enabled,
    thinking_depth,
)

from .auth_routes import auth_ready, current_user_id
from .bounded_request_body import RequestBodyTooLarge, read_bounded_request_body
from .central_model_route_runtime import _blocked_models_from_store, resolve_chat_tier_route
from .history_constants import PRODUCT_SCOPE_CHAT
from .history_ids import validate_conversation_id
from .history_store_conversations import read_conversation_options, save_conversation_options
from . import member_grade_access
from .member_grade_access import selected_admin_denial, selected_grade_denial, verified_member_grade
from .b14_model_ops_source import MAX_REQUEST_BYTES
from . import tier_order_runtime
from .model_policy import ADMIN_B14_MODEL_ID
from .platform_model_authority import is_model_admin
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

PATH = "/api/chat/conversation-options"
_NO_STORE = {"Cache-Control": "private, no-store"}
_GRADE_LABELS = {"free": "Free", "plus": "Plus", "pro": "Pro", "max": "Max", "admin": "관리자"}


class OptionsUnavailable(Exception):
    pass


class OptionsConversationNotFound(Exception):
    pass


@dataclass(frozen=True)
class ConversationPlan:
    model_id: str
    selection: dict
    wire: ConversationTurnOptions


def _response(code: str, message: str, status: int) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status, headers=_NO_STORE)


def _max_model_allowlist(request) -> tuple[str, ...] | None:
    """The operator-curated Max selection list from private ops config.

    The path comes from settings or the environment; the file itself is
    host-side configuration and never ships in the repository. Absent or
    unreadable config answers None and the caller falls back to the grade
    roster, so the pre-existing selection set is the initial value.
    """
    settings = getattr(request.app.state, "settings", None)
    path = getattr(settings, "model_allowlist_path", None) or os.environ.get(
        "PADIEM_CHAT_MODEL_ALLOWLIST_PATH"
    )
    if not path:
        return None
    try:
        data = json.loads(Path(str(path)).read_text(encoding="utf-8"))
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="conversation_model_options", stage="max_model_allowlist", exc=exc)
        return None
    raw = data.get("max") if isinstance(data, dict) else data
    if not isinstance(raw, list) or not all(isinstance(item, str) and item for item in raw):
        return None
    return tuple(dict.fromkeys(raw))


def options_unavailable() -> JSONResponse:
    return _response("conversation_options_unavailable", "대화 옵션을 확인하지 못했어요. 잠시 후 다시 시도해 주세요.", 503)


def input_rejected(limit: int | None) -> JSONResponse:
    return _response("input_too_long", input_too_long_message(limit), 422)


def _missing_conversation() -> JSONResponse:
    return _response("not_found", "대화를 찾을 수 없습니다.", 404)


def _opaque_ref(secret: str, grade: str, model_id: str) -> str:
    payload = f"padiem-chat/conversation-model/v1\n{grade}\n{model_id}"
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


async def _resolve_effective_grade(request, uid: str | None, requested) -> str | JSONResponse:
    # A verified administrator may explicitly select any grade; without a
    # selection the administrator grade stands. Members are pinned to their
    # verified member grade: naming a different grade is refused outright,
    # never silently re-routed to another grade's order.
    if await is_model_admin(request, uid) is True:
        chosen = str(requested or "").strip().lower()
        return chosen if chosen in CONVERSATION_GRADES else "admin"
    allowed = await verified_member_grade(request, uid)
    if isinstance(allowed, JSONResponse):
        return allowed
    chosen = str(requested or "").strip().lower()
    if chosen == "admin" or (chosen in member_grade_access.GRADES
                             and member_grade_access.GRADES.index(chosen) > member_grade_access.GRADES.index(allowed)):
        return _response("grade_not_selectable", "등급은 계정 등급으로 고정됩니다.", 403)
    return allowed


@dataclass(frozen=True)
class GradeOptions:
    grade: str
    administrator: bool
    default_model: str
    models: dict
    choose_model: bool
    secret: str = field(repr=False, compare=False)

    def show_models(self) -> bool:
        # #9569 대표 결정: 실제 모델 이름(등록 모델 표시 이름 포함)은
        # 관리자 세션에서만 나간다. 회원 등급으로 모델 선택이 허용된
        # 등급(max)이라도 이름은 숨긴다 — 등급 이름만 보인다.
        return self.administrator or self.grade == "admin"

    def references(self) -> dict[str, str]:
        # Opaque refs are safe to accept back even when model names stay
        # hidden: show_models only governs label visibility, not selection.
        if not self.choose_model:
            return {}
        return {_opaque_ref(self.secret, self.grade, model_id): model_id for model_id in self.models}

    def policy(self, model_id: str) -> dict:
        return self.models[model_id].get("conversation_policy", {}).get(self.grade, {})

    def basis(self, model_id: str) -> str:
        policy = json.dumps(self.policy(model_id), sort_keys=True, separators=(",", ":"))
        return _opaque_ref(self.secret, self.grade, f"{model_id}\n{policy}")

    def selection(self, raw: Any) -> tuple[str, dict]:
        # #9653: depth is stored and sent as the concrete effective value,
        # never null-for-default. Null meant different things at each hop
        # (display re-derived it from the first model row, the turn grade
        # could discard it, the platform re-derived it per attempted model),
        # so the shown depth could silently differ from the applied one.
        # A tier or basis reset still drops the model choice, but the
        # requested depth is re-resolved against this grade's row below:
        # honored when allowed, clamped to the grade default when not.
        requested_depth = raw.get("depth") if isinstance(raw, dict) else None
        if not isinstance(raw, dict) or raw.get("tier", self.grade) != self.grade:
            raw = {}
        ref = raw.get("model")
        references = self.references()
        chosen_model = references.get(ref) if isinstance(ref, str) else None
        if ref is not None and chosen_model is None:
            # The model was disabled or left this grade. Its choices do not
            # transfer to the grade's newly resolved model.
            raw = {}
        model_id = chosen_model or self.default_model
        row = self.policy(model_id)
        basis = self.basis(model_id)
        if raw.get("basis", basis) != basis:
            raw = {}
        depth = thinking_depth(row, requested_depth)
        length = input_length(row, raw.get("input_chars"), administrator=self.administrator)
        return model_id, {
            "tier": self.grade,
            "model": ref if chosen_model is not None else None,
            "basis": basis,
            "depth": depth,
            "input_chars": length if length != input_length(row, None, administrator=self.administrator) else None,
        }

    def public(self, raw: Any) -> dict:
        _, selected = self.selection(raw)
        options = []
        for index, (model_id, row) in enumerate(self.models.items(), start=1):
            policy = self.policy(model_id)
            input_default = input_length(policy, None, administrator=self.administrator)
            input_max = input_length(policy, policy.get("input_max"), administrator=self.administrator)
            # #9569: 회원 세션에는 등급 이름만 보내고 모델 목록·입력 길이를
            # 싣지 않는다. 생각 깊이 기본값·선택지는 등급별 서버 규칙 그대로.
            if not self.show_models():
                options.append({
                    "ref": None,
                    "label": None,
                    "basis": self.basis(model_id),
                    "depth_default": thinking_depth(policy, None),
                    "depth_choices": policy.get("allowed_depths", []) if policy.get("depth_supported") else [],
                    "input_default": None,
                    "input_max": None,
                })
                continue
            label = row["name"] if self.grade in ("max", "admin") else f"Padiem {_GRADE_LABELS[self.grade]} {index}"
            options.append({
                "ref": _opaque_ref(self.secret, self.grade, model_id) if self.choose_model else None,
                "label": label if self.choose_model else None,
                "basis": self.basis(model_id),
                "depth_default": thinking_depth(policy, None),
                "depth_choices": policy.get("allowed_depths", []) if policy.get("depth_supported") else [],
                "input_default": input_default,
                "input_max": input_max,
            })
        return {"tier": self.grade, "models": options, "selection": selected,
                "administrator": self.administrator, "show_models": self.show_models(),
                "grade_label": _GRADE_LABELS.get(self.grade, self.grade)}

    def plan(self, raw: Any, user_text: str) -> ConversationPlan:
        model_id, selection = self.selection(raw)
        return ConversationPlan(model_id, selection, ConversationTurnOptions(
            self.grade, self.administrator, len(user_text), selection["depth"], selection["input_chars"],
            model_override=model_id != self.default_model,
        ))


async def load_grade_options(request, user_id: str, grade: str, route=None) -> GradeOptions | None:
    """The central route supplies the default. Only registered, eligible rows can expand its UI."""
    resolver = getattr(request.app.state, "b14_model_choice_resolver", None)
    read = getattr(resolver, "conversation_catalog", None)
    if not callable(read):
        return None
    try:
        catalog = await read()
        if catalog is None:
            # A B14 version without the conversation catalog retains its
            # existing grade route during a staggered rollout.
            return None
        models, toggles, rosters = catalog
        verified_admin = await is_model_admin(request, user_id) is True
        if grade == "admin":
            # #10261: the administrator grade follows the model server's order.
            await tier_order_runtime.refresh_from_request(request)
            default_model, fallback = (
                tier_order_runtime.cached_primary("admin") or ADMIN_B14_MODEL_ID, None)
        else:
            route = route or await resolve_chat_tier_route(request, grade)
            if not route.ok:
                raise OptionsUnavailable
            default_model, fallback = route.model_id, route.fallback_model_id
        administrator = grade == "admin" or verified_admin
        blocks = await _blocked_models_from_store(
            getattr(request.app.state, "central_model_policy_store", None),
            "chat", "MAX" if grade == "admin" else grade.upper(),
        )
        active = {
            row["model_id"]: row for row in models
            if row["b14_enabled"] and not row["owner_excluded"] and row["model_id"] not in blocks
        }
        if default_model not in active:
            default_model = fallback
        if default_model not in active:
            raise OptionsUnavailable
        if not verified_admin:
            # Recovery-only rows can be dispatched by B14 after a failure,
            # but must never enter member options, even via a Max allowlist.
            active = {model_id: row for model_id, row in active.items()
                      if row.get("fallback_only") is not True}
            if default_model not in active:
                raise OptionsUnavailable
        eligible = {default_model: active[default_model]}
        if verified_admin and grade == "admin":
            # At the administrator grade every registered model is selectable;
            # blocked and excluded rows never enter the active set above.
            eligible.update(active)
        elif model_selection_enabled(toggles, grade):
            # Max selection is bounded by the operator allowlist, kept apart
            # from the grade roster. With no private config the current
            # roster visibility stands as the initial allowlist. Other
            # grades expand only when their operator toggle is on.
            allowed = _max_model_allowlist(request) if grade == "max" else None
            if allowed is not None:
                for model_id in allowed:
                    if model_id in active:
                        eligible[model_id] = active[model_id]
            else:
                for model_id, row in active.items():
                    tiers = row.get("visible_tiers")
                    visible = grade in tiers if tiers is not None else model_id in rosters.get(grade, ())
                    if visible:
                        eligible[model_id] = row
        secret = request.app.state.settings.session_secret
        if not isinstance(secret, str) or not secret:
            raise OptionsUnavailable
        alternatives = any(model_id != default_model for model_id in eligible)
        return GradeOptions(grade, administrator, default_model, eligible, alternatives, secret)
    except Exception:
        raise OptionsUnavailable from None


async def _stored_choice(request, uid: str, cid: str | None) -> dict:
    if cid is None:
        return {}
    store = request.app.state.history_store
    # #9559: 클래스 일치 검사는 COM2 queue 래퍼 저장소를 막는다. 읽는 공개
    # 메서드가 있는지가 계약이며, 래퍼는 그 이름으로 안쪽 저장소에 닿는다.
    if not callable(getattr(store, "read_conversation_options", None)):
        return {}
    value = await read_conversation_options(store, uid, cid, product_scope=PRODUCT_SCOPE_CHAT)
    if value is None:
        raise OptionsConversationNotFound
    return value


def _limit_for_turn(options: GradeOptions, plan: ConversationPlan) -> int | None:
    return input_length(options.policy(plan.model_id), plan.wire.input_chars, administrator=options.administrator)


async def prepare_conversation_turn(
    request, uid: str | None, raw: dict, user_text: str, cid: str | None, *, route=None,
) -> tuple[JSONResponse | None, ConversationPlan | None]:
    if uid is None or raw.get("custom") is not None:
        return None, None
    resolved = await _resolve_effective_grade(request, uid, raw.get("tier"))
    if isinstance(resolved, JSONResponse):
        return resolved, None
    grade = resolved
    try:
        options = await load_grade_options(request, uid, grade, route)
        if options is None:
            return None, None
        saved = await _stored_choice(request, uid, cid)
    except OptionsConversationNotFound:
        return _missing_conversation(), None
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="conversation_model_options", stage="prepare_turn_load", exc=exc)
        return options_unavailable(), None
    if saved and saved.get("tier") == grade:
        _, normalized = options.selection(saved)
        if normalized != saved:
            store = request.app.state.history_store
            try:
                await save_conversation_options(
                    store, uid, cid, normalized, product_scope=PRODUCT_SCOPE_CHAT, previous=saved,
                )
            except Exception as exc:
                log_swallowed_failure(
                    _LOG, event="conversation_model_options", stage="prepare_turn_save", exc=exc)
                return options_unavailable(), None
    supplied = raw["conversation_options"] if "conversation_options" in raw else saved
    if "conversation_options" in raw and isinstance(supplied, dict):
        supplied_ref = supplied.get("model")
        if isinstance(supplied_ref, str) and supplied_ref and supplied_ref not in options.references():
            return _response("model_not_selectable", "이 계정에서 고를 수 없는 모델입니다.", 403), None
    plan = options.plan(supplied, user_text)
    limit = _limit_for_turn(options, plan)
    if limit is not None and plan.wire.text_length > limit:
        return input_rejected(limit), None
    return None, plan


def turn_options_for_request(request) -> ConversationTurnOptions | None:
    plan = getattr(getattr(request, "state", None), "conversation_model_plan", None)
    return plan.wire if plan is not None else None


def turn_dispatch_kwargs(request) -> dict:
    turn = turn_options_for_request(request)
    return {"conversation_options": turn} if turn is not None else {}


def fallback_turn_options(request) -> ConversationTurnOptions | None:
    # #9653: the fallback dispatch keeps the concrete depth; the platform
    # re-resolves it against the attempted model's grade row (honored when
    # allowed, clamped to that row's default when not) instead of the chat
    # layer silently dropping it to an implicit default here.
    turn = turn_options_for_request(request)
    return replace(turn, input_chars=None, model_override=False) if turn is not None else None


async def conversation_options_endpoint(request) -> JSONResponse:
    uid = current_user_id(request) if auth_ready(request) else None
    if uid is None:
        return _response("unauthorized", "로그인이 필요합니다.", 401)
    grade = request.query_params.get("tier", "free").strip().lower()
    denial = await selected_admin_denial(request, uid) if grade == "admin" else await selected_grade_denial(request, uid, grade)
    if denial is not None:
        return denial
    # Grade designation is enforced above for refusal and resolved to the
    # effective grade below, matching prepare_conversation_turn.
    try:
        cid = validate_conversation_id(request.query_params.get("conversation_id"))
    except ValueError:
        return _missing_conversation()
    if request.method == "PUT" and cid is None:
        return _missing_conversation()
    # #9653: the picker must show the same grade policies the turn applies.
    # Members are pinned to their verified grade at turn time, so resolve
    # that effective grade here too instead of honoring a lower picked tier
    # for display, storage, and normalization.
    resolved = await _resolve_effective_grade(request, uid, grade)
    if isinstance(resolved, JSONResponse):
        return resolved
    grade = resolved
    try:
        options = await load_grade_options(request, uid, grade)
        if options is None:
            return JSONResponse({"tier": grade, "models": [], "selection": {}}, headers=_NO_STORE)
        raw = await _stored_choice(request, uid, cid)
        if request.method == "PUT":
            raw = json.loads(await read_bounded_request_body(request, max_bytes=MAX_REQUEST_BYTES))
            if not isinstance(raw, dict) or set(raw) - {"tier", "model", "basis", "depth", "input_chars"}:
                return _response("invalid_request", "대화 옵션 형식을 확인해 주세요.", 422)
            if isinstance(raw.get("model"), str) and raw["model"] and raw["model"] not in options.references():
                return _response("model_not_selectable", "이 계정에서 고를 수 없는 모델입니다.", 403)
            _, normalized = options.selection(raw)
            store = request.app.state.history_store
            if not (callable(getattr(store, "read_conversation_options", None))
                    and callable(getattr(store, "save_conversation_options", None))):
                return options_unavailable()
            changed = await save_conversation_options(
                store, uid, cid, normalized, product_scope=PRODUCT_SCOPE_CHAT,
            )
            if not changed:
                return _missing_conversation()
            raw = normalized
        return JSONResponse(options.public(raw), headers=_NO_STORE)
    except (ValueError, RequestBodyTooLarge):
        return _response("invalid_request", "대화 옵션 형식을 확인해 주세요.", 422)
    except OptionsConversationNotFound:
        return _missing_conversation()
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="conversation_model_options", stage="options_endpoint", exc=exc)
        return options_unavailable()
