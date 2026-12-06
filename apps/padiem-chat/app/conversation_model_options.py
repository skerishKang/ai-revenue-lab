"""Conversation options from the signed B14 catalog and the verified grade."""
from __future__ import annotations

import hashlib
import hmac
import json
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from typing import Any

from starlette.responses import JSONResponse

from padiem_ai_core.conversation_options import (
    ConversationTurnOptions,
    conversation_turn_scope,
    input_length,
    input_too_long_message,
    model_selection_enabled,
    thinking_depth,
)

from .auth_routes import auth_ready, current_user_id
from .bounded_request_body import RequestBodyTooLarge, read_bounded_request_body
from .central_model_route_runtime import _blocked_models_from_store, chat_request_tier_context, resolve_chat_tier_route
from .history_constants import PRODUCT_SCOPE_CHAT
from .history_ids import validate_conversation_id
from .member_grade_access import selected_admin_denial, selected_grade_denial
from .b14_model_ops_source import MAX_REQUEST_BYTES
from .model_policy import ADMIN_B14_MODEL_ID
from .platform_model_authority import is_model_admin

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


def options_unavailable() -> JSONResponse:
    return _response("conversation_options_unavailable", "대화 옵션을 확인하지 못했어요. 잠시 후 다시 시도해 주세요.", 503)


def input_rejected(limit: int | None) -> JSONResponse:
    return _response("input_too_long", input_too_long_message(limit), 422)


def _missing_conversation() -> JSONResponse:
    return _response("not_found", "대화를 찾을 수 없습니다.", 404)


def _opaque_ref(secret: str, grade: str, model_id: str) -> str:
    payload = f"padiem-chat/conversation-model/v1\n{grade}\n{model_id}"
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class GradeOptions:
    grade: str
    administrator: bool
    default_model: str
    models: dict
    choose_model: bool
    secret: str = field(repr=False, compare=False)

    def references(self) -> dict[str, str]:
        if not self.choose_model:
            return {}
        return {_opaque_ref(self.secret, self.grade, model_id): model_id for model_id in self.models}

    def policy(self, model_id: str) -> dict:
        return self.models[model_id].get("conversation_policy", {}).get(self.grade, {})

    def basis(self, model_id: str) -> str:
        policy = json.dumps(self.policy(model_id), sort_keys=True, separators=(",", ":"))
        return _opaque_ref(self.secret, self.grade, f"{model_id}\n{policy}")

    def selection(self, raw: Any) -> tuple[str, dict]:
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
        depth = thinking_depth(row, raw.get("depth"))
        length = input_length(row, raw.get("input_chars"), administrator=self.administrator)
        return model_id, {
            "tier": self.grade,
            "model": ref if chosen_model is not None else None,
            "basis": basis,
            "depth": depth if depth != thinking_depth(row, None) else None,
            "input_chars": length if length != input_length(row, None, administrator=self.administrator) else None,
        }

    def public(self, raw: Any) -> dict:
        _, selected = self.selection(raw)
        options = []
        for index, (model_id, row) in enumerate(self.models.items(), start=1):
            policy = self.policy(model_id)
            input_default = input_length(policy, None, administrator=self.administrator)
            input_max = input_length(policy, policy.get("input_max"), administrator=self.administrator)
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
        return {"tier": self.grade, "models": options, "selection": selected}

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
        if grade == "admin":
            default_model, fallback = ADMIN_B14_MODEL_ID, None
        else:
            route = route or await resolve_chat_tier_route(request, grade)
            if not route.ok:
                raise OptionsUnavailable
            default_model, fallback = route.model_id, route.fallback_model_id
        administrator = grade == "admin" or await is_model_admin(request, user_id) is True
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
        eligible = {default_model: active[default_model]}
        if model_selection_enabled(toggles, grade):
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
    read = getattr(request.app.state.history_store, "conversation_model_options", None)
    if not callable(read):
        return {}
    value = await read(uid, cid, product_scope=PRODUCT_SCOPE_CHAT)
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
    grade = str(raw.get("tier", "free")).strip().lower()
    try:
        options = await load_grade_options(request, uid, grade, route)
        if options is None:
            return None, None
        saved = await _stored_choice(request, uid, cid)
    except OptionsConversationNotFound:
        return _missing_conversation(), None
    except Exception:
        return options_unavailable(), None
    if saved and saved.get("tier") == grade:
        _, normalized = options.selection(saved)
        if normalized != saved:
            store = request.app.state.history_store
            try:
                await store.save_conversation_model_options(
                    uid, cid, normalized, product_scope=PRODUCT_SCOPE_CHAT, previous=saved,
                )
            except Exception:
                return options_unavailable(), None
    supplied = raw["conversation_options"] if "conversation_options" in raw else saved
    plan = options.plan(supplied, user_text)
    limit = _limit_for_turn(options, plan)
    if limit is not None and plan.wire.text_length > limit:
        return input_rejected(limit), None
    return None, plan


@asynccontextmanager
async def chat_conversation_route(request, grade: str, plan: ConversationPlan | None):
    model = plan.model_id if plan is not None else None
    with conversation_turn_scope(plan.wire if plan is not None else None):
        async with chat_request_tier_context(request, grade, model_id=model) as binding:
            yield binding


def turn_dispatch_kwargs(request) -> dict:
    plan = getattr(request.state, "conversation_model_plan", None)
    return {"conversation_options": plan.wire} if plan is not None else {}


def fallback_turn_options(request) -> ConversationTurnOptions | None:
    plan = getattr(request.state, "conversation_model_plan", None)
    return replace(plan.wire, depth=None, input_chars=None, model_override=False) if plan is not None else None


async def conversation_options_endpoint(request) -> JSONResponse:
    uid = current_user_id(request) if auth_ready(request) else None
    if uid is None:
        return _response("unauthorized", "로그인이 필요합니다.", 401)
    grade = request.query_params.get("tier", "free").strip().lower()
    denial = await selected_admin_denial(request, uid) if grade == "admin" else await selected_grade_denial(request, uid, grade)
    if denial is not None:
        return denial
    try:
        cid = validate_conversation_id(request.query_params.get("conversation_id"))
    except ValueError:
        return _missing_conversation()
    if request.method == "PUT" and cid is None:
        return _missing_conversation()
    try:
        options = await load_grade_options(request, uid, grade)
        if options is None:
            return JSONResponse({"tier": grade, "models": [], "selection": {}}, headers=_NO_STORE)
        raw = await _stored_choice(request, uid, cid)
        if request.method == "PUT":
            raw = json.loads(await read_bounded_request_body(request, max_bytes=MAX_REQUEST_BYTES))
            if not isinstance(raw, dict) or set(raw) - {"tier", "model", "basis", "depth", "input_chars"}:
                return _response("invalid_request", "대화 옵션 형식을 확인해 주세요.", 422)
            _, normalized = options.selection(raw)
            store = request.app.state.history_store
            changed = await store.save_conversation_model_options(
                uid, cid, normalized, product_scope=PRODUCT_SCOPE_CHAT,
            )
            if not changed:
                return _missing_conversation()
            raw = normalized
        return JSONResponse(options.public(raw), headers=_NO_STORE)
    except (ValueError, RequestBodyTooLarge):
        return _response("invalid_request", "대화 옵션 형식을 확인해 주세요.", 422)
    except OptionsConversationNotFound:
        return _missing_conversation()
    except Exception:
        return options_unavailable()
