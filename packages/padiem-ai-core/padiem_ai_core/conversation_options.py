"""Shared options for one verified Chat/Claw turn and its B14 dispatch."""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from .tier_limits import limits_for_admin

CONVERSATION_GRADES = ("free", "plus", "pro", "max", "admin")
DEPTHS = ("off", "normal", "deep")


def model_selection_enabled(settings: Mapping[str, bool], grade: str) -> bool:
    return settings.get(grade, grade in ("max", "admin"))


def input_length(policy: Mapping[str, Any], requested: Any, *, administrator: bool) -> int | None:
    """Resolve the current member row, then its operator-selected interval."""
    member_limit = limits_for_admin(administrator).ui_chat_message_chars
    if member_limit is None:
        return None
    default = policy.get("input_default")
    maximum = policy.get("input_max")
    if default is None or maximum is None:
        return member_limit
    maximum = min(maximum, member_limit)
    default = min(default, maximum)
    if type(requested) is int and default <= requested <= maximum:
        return requested
    return default


def thinking_depth(policy: Mapping[str, Any], requested: Any) -> str | None:
    if not policy.get("depth_supported"):
        return None
    if isinstance(requested, str) and requested in policy["allowed_depths"]:
        return requested
    return policy["depth_default"]


def input_too_long_message(length: int | None = None) -> str:
    limit = f"이번 대화의 입력 길이 한도는 {length:,}자예요." if length is not None else "모델에 보낼 입력이 너무 길어요."
    return f"{limit} 핵심만 남기거나 여러 메시지로 나눠 보내 주세요."


@dataclass(frozen=True, slots=True)
class ConversationTurnOptions:
    """Signed service-to-service options. The browser never reports its role or length."""

    grade: str
    administrator: bool
    text_length: int
    depth: str | None = None
    input_chars: int | None = None
    model_override: bool = False

    @classmethod
    def parse(cls, raw: Any) -> ConversationTurnOptions:
        if not isinstance(raw, Mapping) or set(raw) != {
            "grade", "administrator", "text_length", "depth", "input_chars", "model_override",
        }:
            raise ValueError("invalid conversation turn options")
        grade, administrator = raw["grade"], raw["administrator"]
        length, depth, input_chars = raw["text_length"], raw["depth"], raw["input_chars"]
        model_override = raw["model_override"]
        if (
            type(model_override) is not bool or grade not in CONVERSATION_GRADES or type(administrator) is not bool
            or (grade == "admin" and not administrator)
            or type(length) is not int or length < 0
            or (depth is not None and depth not in DEPTHS)
            or (input_chars is not None and (type(input_chars) is not int or input_chars <= 0))
        ):
            raise ValueError("invalid conversation turn options")
        return cls(grade, administrator, length, depth, input_chars, model_override)

    def to_dict(self) -> dict[str, Any]:
        return {
            "grade": self.grade,
            "administrator": self.administrator,
            "text_length": self.text_length,
            "depth": self.depth,
            "input_chars": self.input_chars,
            "model_override": self.model_override,
        }


_CURRENT_TURN: ContextVar[ConversationTurnOptions | None] = ContextVar("conversation_turn", default=None)


@contextmanager
def conversation_turn_scope(options: ConversationTurnOptions | None):
    token = _CURRENT_TURN.set(options)
    try:
        yield
    finally:
        _CURRENT_TURN.reset(token)


def current_turn_options() -> ConversationTurnOptions | None:
    return _CURRENT_TURN.get()
