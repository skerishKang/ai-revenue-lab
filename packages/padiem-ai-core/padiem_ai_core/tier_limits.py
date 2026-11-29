"""Product limits shared by applications. Pass the server's verified grade decision."""
from __future__ import annotations

from dataclasses import dataclass

from . import pc_tool_limits

#: Designer preview app (#9101). Each is a member row value kept as it was; the
#: administrator row has no bound of ours. A model route or provider that cannot
#: take a request or an answer reports that itself; it is not cut here.
DESIGNER_MODEL_REQUEST_SECONDS_MEMBER = 120
DESIGNER_GENERATED_HTML_CHARS_MEMBER = 200_000
DESIGNER_GENERATED_CSS_CHARS_MEMBER = 120_000
DESIGNER_GENERATED_JS_CHARS_MEMBER = 120_000
DESIGNER_PROMPT_CHARS_MEMBER = 8_000
DESIGNER_STATE_VALUE_CHARS_MEMBER = 4_000
DESIGNER_STATE_VALUES_MEMBER = 200


@dataclass(frozen=True)
class TierLimits:
    custom_answer_chars: int | None
    custom_model_count: int | None
    custom_request_seconds: float | None
    designer_model_request_seconds: int | None
    designer_generated_html_chars: int | None
    designer_generated_css_chars: int | None
    designer_generated_js_chars: int | None
    designer_prompt_chars: int | None
    designer_state_value_chars: int | None
    designer_state_values: int | None


MEMBER_LIMITS = TierLimits(
    custom_answer_chars=200_000,
    custom_model_count=500,
    custom_request_seconds=120.0,
    designer_model_request_seconds=DESIGNER_MODEL_REQUEST_SECONDS_MEMBER,
    designer_generated_html_chars=DESIGNER_GENERATED_HTML_CHARS_MEMBER,
    designer_generated_css_chars=DESIGNER_GENERATED_CSS_CHARS_MEMBER,
    designer_generated_js_chars=DESIGNER_GENERATED_JS_CHARS_MEMBER,
    designer_prompt_chars=DESIGNER_PROMPT_CHARS_MEMBER,
    designer_state_value_chars=DESIGNER_STATE_VALUE_CHARS_MEMBER,
    designer_state_values=DESIGNER_STATE_VALUES_MEMBER,
)
ADMIN_LIMITS = TierLimits(
    custom_answer_chars=None,
    custom_model_count=None,
    custom_request_seconds=None,
    designer_model_request_seconds=None,
    designer_generated_html_chars=None,
    designer_generated_css_chars=None,
    designer_generated_js_chars=None,
    designer_prompt_chars=None,
    designer_state_value_chars=None,
    designer_state_values=None,
)


def for_pc_limits(verified: pc_tool_limits.PcToolLimits) -> TierLimits:
    """Project the existing verified row. An unknown row keeps member limits."""
    return ADMIN_LIMITS if verified is pc_tool_limits.ADMIN_LIMITS else MEMBER_LIMITS


def limits_for_admin(is_admin: bool) -> TierLimits:
    return for_pc_limits(pc_tool_limits.limits_for_admin(is_admin))
