"""Validate owner registry options and translate product depth to the installed wire."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from padiem_ai_core.conversation_bounds import (
    CONVERSATION_GRADES,
    DEPTHS,
    ConversationTurnOptions,
    input_length,
    input_too_long_message,
    model_input_budget,
    model_selection_enabled,
    thinking_depth,
)
from padiem_ai_core.tier_limits import limits_for_admin

from .errors import PilotError


class ConversationInputTooLong(PilotError):
    def __init__(self, length: int | None = None) -> None:
        super().__init__("input_too_long", input_too_long_message(length), 422)


# Only adapters that already serve platform completions can take a depth profile.
# The native level API cannot disable reasoning. A budget model may declare an
# explicit zero; all positive budgets are supplied by the registry operator.
_EFFORT = {"off": "none", "normal": "medium", "deep": "high"}
_LEVEL = {"normal": "MEDIUM", "deep": "HIGH"}


def supported_depth_wires(provider_id: str, wire_format: str | None) -> tuple[str, ...]:
    from .google_provider import GOOGLE_PROVIDER_ID
    from .model_admin_probe import CHAT_COMPLETIONS

    if provider_id == GOOGLE_PROVIDER_ID:
        return ("level", "budget")
    if provider_id == "opencode-go":
        return ()
    if wire_format in (None, CHAT_COMPLETIONS):
        return ("effort",)
    return ()


def validate_selection(raw: Any) -> None:
    if not isinstance(raw, dict) or any(
        grade not in CONVERSATION_GRADES or type(enabled) is not bool
        for grade, enabled in raw.items()
    ):
        raise ValueError("invalid conversation model selection")


def validate_model_policies(model: dict, provider: dict) -> None:
    if "conversation_policy" not in model:
        return
    raw = model["conversation_policy"]
    if not isinstance(raw, dict):
        raise ValueError("invalid conversation model policy")
    wires = supported_depth_wires(model["provider_id"], provider.get("wire_format"))
    context = model_input_budget(model["context_window"])
    for grade, row in raw.items():
        if grade not in CONVERSATION_GRADES or not isinstance(row, dict) or set(row) != {
            "depth_supported", "depth_default", "allowed_depths", "depth_wire",
            "depth_budgets", "input_default", "input_max",
        }:
            raise ValueError("invalid conversation grade policy")
        _validate_input(grade, row, context)
        _validate_depth(row, wires, model["context_window"])


def input_char_ceiling(context: int | None, grade: str) -> int | None:
    allowance = limits_for_admin(grade == "admin").ui_chat_message_chars
    return min(allowance, context) if allowance is not None and context is not None else None


def _validate_input(grade: str, row: dict, context: int | None) -> None:
    default, maximum = row["input_default"], row["input_max"]
    if default is None and maximum is None:
        return
    ceiling = input_char_ceiling(context, grade)
    if (
        ceiling is None or type(default) is not int or type(maximum) is not int
        or not 0 < default <= maximum <= ceiling
    ):
        raise ValueError("invalid conversation input interval")


def _validate_depth(row: dict, wires: tuple[str, ...], context: int) -> None:
    supported, default = row["depth_supported"], row["depth_default"]
    allowed, wire, budgets = row["allowed_depths"], row["depth_wire"], row["depth_budgets"]
    if type(supported) is not bool or not isinstance(allowed, list) or not isinstance(budgets, dict):
        raise ValueError("invalid conversation depth policy")
    if not supported:
        if default is not None or allowed or wire is not None or budgets:
            raise ValueError("unsupported depth declares options")
        return
    if (
        wire not in wires or not allowed or default not in allowed
        or any(depth not in DEPTHS for depth in allowed) or len(set(allowed)) != len(allowed)
        or (wire == "level" and any(depth not in _LEVEL for depth in allowed))
    ):
        raise ValueError("invalid conversation depths for the wire")
    if wire != "budget":
        if budgets:
            raise ValueError("depth budgets require a budget wire")
        return
    if set(budgets) != set(allowed) or not context:
        raise ValueError("depth budgets must cover the allowed depths")
    ordered = [budgets[depth] for depth in DEPTHS if depth in budgets]
    if any(type(value) is not int or not 0 <= value <= context for value in ordered):
        raise ValueError("invalid depth budget")
    if any(left >= right for left, right in zip(ordered, ordered[1:])):
        raise ValueError("depth budgets must increase")
    if ("off" in budgets and budgets["off"] != 0) or any(
        not budgets[depth] for depth in budgets if depth != "off"
    ):
        raise ValueError("only off uses a zero depth budget")


@dataclass(frozen=True, slots=True)
class WireDepth:
    effort: str | None = None
    level: str | None = None
    budget: int | None = None

    def compatible(self) -> dict:
        if self.effort is not None:
            return {"reasoning_effort": self.effort}
        config = {}
        if self.level is not None:
            config = {"thinking_level": self.level.lower()}
        elif self.budget is not None:
            config = {"thinking_budget": self.budget}
        return {"extra_body": {"google": {"thinking_config": config}}} if config else {}

    def native(self) -> dict:
        if self.level is not None:
            return {"thinkingLevel": self.level}
        if self.budget is not None:
            return {"thinkingBudget": self.budget}
        return {}


def turn_depth(
    model_id: str, turn: ConversationTurnOptions | None, *, selected_model: str | None,
) -> WireDepth | None:
    """Re-resolve against the actual attempted model, including a designated fallback."""
    if turn is None:
        return None
    from .catalog import get_catalog_by_id

    model = get_catalog_by_id(model_id)
    row = (model.conversation_policy or {}).get(turn.grade) if model is not None else None
    on_selected_model = model_id == selected_model
    if turn.model_override and on_selected_model:
        from .model_registry_file import CONVERSATION_MODEL_SELECTION
        from .tier_fallback import selectable_tier_fallback

        visible = model.visible_tiers if model is not None else ()
        eligible = turn.grade in visible if visible is not None else model_id in selectable_tier_fallback().get(turn.grade, ())
        if not eligible or not model_selection_enabled(CONVERSATION_MODEL_SELECTION, turn.grade):
            raise PilotError("conversation_options_changed", "모델 설정이 바뀌었어요. 다시 시도해 주세요.", 422)
    requested_length = turn.input_chars if on_selected_model else None
    limit = input_length(row or {}, requested_length, administrator=turn.administrator)
    if limit is not None and turn.text_length > limit:
        raise ConversationInputTooLong(limit)
    if row is None:
        return None
    # #9653: a fallback attempt honors the requested concrete depth when
    # this attempt's grade row allows it (thinking_depth clamps to the row
    # default otherwise) instead of silently substituting the fallback
    # default for a depth the picker showed and the chat layer sent.
    depth = thinking_depth(row, turn.depth)
    if depth is None:
        return WireDepth()
    return _wire_depth(row, depth)


def _wire_depth(row: dict, depth: str) -> WireDepth:
    wire = row["depth_wire"]
    if wire == "effort":
        return WireDepth(effort=_EFFORT[depth])
    if wire == "level":
        return WireDepth(level=_LEVEL[depth])
    return WireDepth(budget=row["depth_budgets"][depth])


def tier_default_depth(model_id: str, grade: str | None) -> WireDepth | None:
    """#9652: the tier default depth for a request that carried no depth.

    Only a model the catalog declares reasoning-capable takes the tier
    default; an unsupported model keeps today's wire (nothing sent). A
    model with no row for the grade, or a row that does not support
    depth, also answers None so the caller's existing fallback stands.
    No input-length or selection rule runs here: those guard a signed
    turn, and an unsigned request has neither.
    """
    if grade is None:
        return None
    from .catalog import get_catalog_by_id
    from .reasoning_policy import reasoning_effort_for_model

    if reasoning_effort_for_model(model_id) is None:
        return None
    model = get_catalog_by_id(model_id)
    row = (model.conversation_policy or {}).get(grade) if model is not None else None
    if row is None:
        return None
    depth = thinking_depth(row, None)
    if depth is None:
        return None
    return _wire_depth(row, depth)
