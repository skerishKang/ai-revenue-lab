from __future__ import annotations

import os
import re

from dataclasses import dataclass
from typing import Any

from .attachments import (
    AttachmentValidationError,
    ImageAttachment,
    parse_attachments,
    parse_attachments_async,
)
from .history import (
    validate_chat_pc_run_id,
    validate_conversation_id,
    validate_project_id,
)
from .model_policy import ModelPolicyError, resolve_model_policy, resolve_tier_policy
from .task_modes import TaskMode, get_task_mode
from .tool_presentations import ToolPresentationDescriptor, get_tool_presentation
from .web_tools import MAX_QUERY_CHARS, SEARCH_QUERY_TOO_LONG_MESSAGE, normalize_public_url

# #4379: a browser request body carries no PADIEM byte total. The reader
# stays incremental, so the body is never materialized past the platform's
# own request limit. The main branch raised this constant to a very large
# finite value; a finite value is still a PADIEM total, so the limit is
# removed instead of enlarged.
MAX_BROWSER_BODY_BYTES: int | None = None
_ALLOWED_ROLES = {"user", "assistant"}
# Routing label for the three 의원3종 utilities. It grants no identity, tier,
# entitlement or tool scope, and it is not an authentication input.
_UTIL_SCOPES = frozenset({"speech", "sns", "meeting"})
# #7297: surface label (Chat vs Claw) on the shared Chat direct execution path.
_PRODUCT_SURFACES = frozenset({"chat", "claw"})
# #6046: the content-country vocabulary shared with project files. The chat
# request no longer accepts a `country` key (B3): it was validated here and then
# never read. `project_file_routes` still uses this set for the project-file
# country filter, which is a live feature and unchanged.
COUNTRIES = frozenset({"kr", "us", "uk", "fr"})


class BrowserRequestError(ValueError):
    code = "invalid_request"
    #: #6921: a short ASCII label naming WHICH contract rule refused the
    #: request. It is journaled by the 422 sites so a refusal can be diagnosed
    #: from the log alone; it never carries user text or request values.
    reason = "invalid_request"

    def __init__(self, message: str = "", *, reason: str | None = None) -> None:
        super().__init__(message)
        if reason is not None:
            self.reason = reason


class AttachmentExpiredRequestError(BrowserRequestError):
    """#10018 (다): a named upload was cleaned up; the browser asks for it again."""
    code = "attachment_expired"
    reason = "attachment_expired"


def _attachment_refusal(exc: Exception) -> BrowserRequestError:
    if getattr(exc, "code", None) == AttachmentExpiredRequestError.code:
        return AttachmentExpiredRequestError(str(exc))
    return BrowserRequestError(str(exc), reason="attachment_invalid")


class StaleChatClientError(BrowserRequestError):
    """A removed browser contract needs a page refresh."""
    code = "stale_chat_client"
    reason = "stale_client"


_RETIRED_TASK_MODES = frozenset({"explain", "write", "translate", "summarize", "code", "brainstorm"})
_STALE_CHAT_MESSAGE = '화면이 오래되었습니다. 새로고침이 필요합니다.'


@dataclass(frozen=True, slots=True)
class BrowserToolRequest:
    tool: ToolPresentationDescriptor
    tool_input: str | None


@dataclass(frozen=True, slots=True)
class CustomModelSelection:
    """Explicit PADIEM Custom provider/model choice (never inferred).

    ``reasoning_effort`` is the BYOK user's own reasoning choice (#6838):
    ``None`` means 기본 (the field is omitted from the upstream wire);
    otherwise one of :data:`CUSTOM_REASONING_EFFORTS` travels unchanged and is
    never silently rewritten.
    """

    provider: str
    model: str
    reasoning_effort: str | None = None


#: The wire values the chat-completions wire accepts for
#: ``reasoning_effort``. The UI offers exactly these plus 기본.
CUSTOM_REASONING_EFFORTS = ("minimal", "low", "medium", "high")


def parse_custom_selection(value: Any) -> CustomModelSelection:
    """Validate one explicit PADIEM Custom selection shared by every product."""
    if not isinstance(value, dict) or not {"provider", "model"} <= set(value) \
            or set(value) - {"provider", "model", "reasoning_effort"}:
        raise BrowserRequestError("PADIEM Custom 선택 형식이 올바르지 않습니다.", reason="custom_shape")
    provider = value.get("provider")
    model = value.get("model")
    if (not isinstance(provider, str) or not provider.strip()
            or not isinstance(model, str) or not model.strip()):
        raise BrowserRequestError("PADIEM Custom 선택 형식이 올바르지 않습니다.", reason="custom_shape")
    reasoning = value.get("reasoning_effort")
    if reasoning is None or reasoning == "":
        reasoning = None
    elif reasoning not in CUSTOM_REASONING_EFFORTS:
        raise BrowserRequestError(
            "추론 강도 값이 올바르지 않습니다. 기본·최소·낮음·중간·높음 중에서 선택해 주세요.",
            reason="custom_reasoning_effort",
        )
    return CustomModelSelection(
        provider=provider.strip(), model=model.strip(), reasoning_effort=reasoning,
    )


def _validate_custom_selection(raw: dict[str, Any]) -> CustomModelSelection | None:
    if "custom" not in raw:
        return None
    custom = parse_custom_selection(raw.get("custom"))
    if "tier" in raw:
        raise BrowserRequestError(
            "PADIEM 제공 모델과 PADIEM Custom을 한 요청에서 함께 선택할 수 없습니다.",
            reason="custom_with_tier",
        )
    return custom


def _validate_tool_request(raw: dict[str, Any]) -> BrowserToolRequest | None:
    tool_value = raw.get("tool")
    has_tool_input = "tool_input" in raw
    if tool_value is None:
        if has_tool_input:
            raise BrowserRequestError("도구 입력을 사용하려면 도구를 함께 선택해 주세요.", reason="tool_input_without_tool")
        return None
    if not isinstance(tool_value, str) or not tool_value.strip():
        raise BrowserRequestError("도구 형식이 올바르지 않습니다.", reason="tool_shape")
    try:
        tool = get_tool_presentation(tool_value.strip())
    except ValueError as exc:
        raise BrowserRequestError(str(exc), reason="tool_unknown") from exc

    value = raw.get("tool_input")
    if tool.id in {"web_search", "deep_research"}:
        if value is None:
            return BrowserToolRequest(tool=tool, tool_input=None)
        if not isinstance(value, str):
            raise BrowserRequestError("검색어 형식이 올바르지 않습니다.", reason="search_query_shape")
        query = value.strip()
        if not query:
            raise BrowserRequestError("검색할 내용을 한 줄로 알려 주세요.", reason="search_query_empty")
        if len(query) > MAX_QUERY_CHARS:
            # #6090: MAX_QUERY_CHARS is the search provider's own query contract.
            # The answer names what the user can do, not the number.
            raise BrowserRequestError(SEARCH_QUERY_TOO_LONG_MESSAGE, reason="search_query_too_long")
        return BrowserToolRequest(tool=tool, tool_input=query)
    if tool.id == "web_fetch":
        if not isinstance(value, str) or not value.strip():
            raise BrowserRequestError("읽을 공개 웹 주소가 필요합니다.", reason="fetch_url_missing")
        try:
            safe_url = normalize_public_url(value)
        except ValueError as exc:
            raise BrowserRequestError(str(exc), reason="fetch_url_invalid") from exc
        return BrowserToolRequest(tool=tool, tool_input=safe_url)
    raise BrowserRequestError("지원하지 않는 도구입니다.", reason="tool_unsupported")


# #9655 default-on kill switch: the server env value below turns the guide
# off for every screen at once, with no code deploy (unset keeps cards on).
_A2UI_CARDS_ENV = "PADIEM_CHAT_A2UI_CARDS_ENABLED"
_A2UI_CARDS_OFF_VALUES = frozenset({"false", "0", "off", "no"})


def declared_a2ui_cards(raw: Any) -> bool:
    """Return the screen's card-capability declaration (#9655 stage 2).

    The screen sends ``a2ui_cards: true`` by default (the same default that
    lets it draw a2ui cards; ``?a2ui=off`` declares nothing). Anything else
    absent is not a declaration: the turn keeps its context unchanged. The
    server env switch above can still refuse every declaration at once.
    Call only after ``_validate_payload_async`` accepted the payload.
    """
    if not (isinstance(raw, dict) and raw.get("a2ui_cards") is True):
        return False
    return os.environ.get(_A2UI_CARDS_ENV, "").strip().lower() not in _A2UI_CARDS_OFF_VALUES


def declared_util_scope(raw: Any) -> str | None:
    """Return the utility scope of a request that declared one.

    Call this only after ``_validate_payload_async`` accepted the payload; the
    re-check here is the trust boundary, not a second validator.
    """
    scope = raw.get("util") if isinstance(raw, dict) else None
    return scope if isinstance(scope, str) and scope in _UTIL_SCOPES else None


def declared_product_surface(raw: Any = None, request: Any = None) -> str:
    """Return the origin screen label ('chat' or 'claw') for a Chat direct turn (#7297)."""
    if isinstance(raw, dict):
        for key in ("product", "surface"):
            candidate = raw.get(key)
            if isinstance(candidate, str) and candidate in _PRODUCT_SURFACES:
                return candidate
    state = getattr(request, "state", None)
    cached = getattr(state, "chat_product_surface", None)
    if isinstance(cached, str) and cached in _PRODUCT_SURFACES:
        return cached
    headers = getattr(request, "headers", None)
    if headers is not None and callable(getattr(headers, "get", None)):
        for header_name in ("x-padiem-product", "x-padiem-surface"):
            candidate = headers.get(header_name)
            if isinstance(candidate, str) and candidate.strip().lower() in _PRODUCT_SURFACES:
                return candidate.strip().lower()
    return "chat"


_KEY_LABEL = re.compile(r"^[A-Za-z0-9_]{1,32}$")


def _unsupported_key_reason(keys: set[object]) -> str:
    """``unsupported_key:<name>`` for the first refused key, or ``:other``.

    Key names are client input; only a plain identifier is echoed into the
    reason label, anything else is reported as ``other``.
    """
    first = sorted(str(key) for key in keys)[0]
    return "unsupported_key:" + (first if _KEY_LABEL.fullmatch(first) else "other")


def _validate_payload_parts(
    raw: Any,
) -> tuple[list[dict[str, str]], TaskMode, BrowserToolRequest | None]:
    if not isinstance(raw, dict):
        raise BrowserRequestError("요청 형식이 올바르지 않습니다.", reason="body_not_object")
    # An old tab can still send fields removed from the current browser contract.
    # Only recognize the known retired keys/modes; unknown input stays invalid.
    if "mode" in raw or "country" in raw or (
        isinstance(raw.get("skill"), str) and raw["skill"].strip() in _RETIRED_TASK_MODES
    ):
        raise StaleChatClientError(_STALE_CHAT_MESSAGE)
    # `mode` is gone, not merely unvalidated: B14 automatic model selection was
    # abolished (#4844), the server accepted only "auto", and the four-mode catalog
    # in `app/chat_modes.py` (자동/빠르게/균형/깊게) had no call site at all. A key that
    # no client may meaningfully set is refused here rather than ignored, so nothing
    # can grow a mode-shaped promise again.
    # The tail order below is a load-bearing literal: test_5015 pins
    # `"pc_run_id", "web_search"}` as the end of this set.
    unsupported = set(raw) - {"messages", "tier", "skill", "tool", "tool_input", "attachments", "conversation_id", "history_reference", "project_id", "timezone", "calendar_turn_id", "custom", "device_id", "util", "product", "surface", "conversation_options", "account_skill", "a2ui_cards", "pc_run_id", "web_search"}
    if unsupported:
        raise BrowserRequestError("지원하지 않는 요청 항목이 있습니다.", reason=_unsupported_key_reason(unsupported))
    if "product" in raw:
        product_val = raw["product"]
        if not isinstance(product_val, str) or product_val not in _PRODUCT_SURFACES:
            raise BrowserRequestError("제품 화면 식별자가 올바르지 않습니다.", reason="product_scope_invalid")
    if "surface" in raw:
        surface_val = raw["surface"]
        if not isinstance(surface_val, str) or surface_val not in _PRODUCT_SURFACES:
            raise BrowserRequestError("제품 화면 식별자가 올바르지 않습니다.", reason="product_scope_invalid")
    if "product" in raw and "surface" in raw and raw["product"] != raw["surface"]:
        raise BrowserRequestError("제품 화면 식별자가 올바르지 않습니다.", reason="product_scope_invalid")
    if "util" in raw:
        util_scope = raw["util"]
        if not isinstance(util_scope, str) or util_scope not in _UTIL_SCOPES:
            raise BrowserRequestError("유틸 업무 식별자가 올바르지 않습니다.", reason="util_scope_invalid")
    # #9655 stage 2: the card-capability declaration is exactly JSON true or
    # absent. Any other value is a malformed declaration, never a truthy hint.
    if "a2ui_cards" in raw and raw["a2ui_cards"] is not True:
        raise BrowserRequestError("카드 표시 형식이 올바르지 않습니다.", reason="a2ui_cards_invalid")
    if "pc_run_id" in raw:
        try:
            validate_chat_pc_run_id(raw.get("pc_run_id"))
        except ValueError as exc:
            raise BrowserRequestError("PC 작업 실행 ID가 올바르지 않습니다.", reason="pc_run_id_invalid") from exc
    if "calendar_turn_id" in raw:
        turn_id = raw["calendar_turn_id"]
        if not isinstance(turn_id, str) or not turn_id.strip() or len(turn_id) > 128:
            raise BrowserRequestError("Calendar 요청 식별자 형식이 올바르지 않습니다.", reason="calendar_turn_id_invalid")

    skill_id = raw.get("skill", "auto")
    if not isinstance(skill_id, str) or not skill_id.strip():
        raise BrowserRequestError("작업 모드 형식이 올바르지 않습니다.", reason="skill_shape")
    try:
        skill = get_task_mode(skill_id.strip())
    except ValueError as exc:
        raise BrowserRequestError(str(exc), reason="skill_unknown") from exc

    messages = raw.get("messages")
    if not isinstance(messages, list) or not messages:
        raise BrowserRequestError("대화 내용은 1개 이상 보내 주세요.", reason="messages_empty")
    out: list[dict[str, str]] = []
    for item in messages:
        if not isinstance(item, dict) or set(item) != {"role", "content"}:
            raise BrowserRequestError("대화 항목 형식이 올바르지 않습니다.", reason="message_shape")
        role = item.get("role")
        content = item.get("content")
        if role not in _ALLOWED_ROLES:
            raise BrowserRequestError("브라우저에서는 사용자와 AI 대화만 보낼 수 있습니다.", reason="message_role")
        if not isinstance(content, str) or not content.strip():
            raise BrowserRequestError("빈 메시지는 보낼 수 없습니다.", reason="message_empty")
        text = content.strip()
        out.append({"role": role, "content": text})
    if not any(item["role"] == "user" for item in out):
        raise BrowserRequestError("사용자 질문이 필요합니다.", reason="no_user_message")

    tool_request = _validate_tool_request(raw)
    return out, skill, tool_request


def _finish_payload(
    raw: dict[str, Any],
    *,
    messages: list[dict[str, str]],
    skill: TaskMode,
    tool_request: BrowserToolRequest | None,
    attachments: tuple[Any, ...],
) -> tuple[list[dict[str, str]], TaskMode, BrowserToolRequest | None, tuple[Any, ...], str | None, str | None, CustomModelSelection | None]:
    if tool_request is not None and any(isinstance(item, ImageAttachment) for item in attachments):
        raise BrowserRequestError("현재는 사진 첨부와 웹 도구를 한 요청에서 함께 사용할 수 없습니다.", reason="image_with_tool")
    custom = _validate_custom_selection(raw)
    if custom is not None and (tool_request is not None or attachments):
        raise BrowserRequestError("PADIEM Custom은 현재 텍스트 대화만 지원합니다.", reason="custom_with_tool_or_attachment")
    try:
        conversation_id = validate_conversation_id(raw.get("conversation_id"))
        project_id = validate_project_id(raw.get("project_id"))
    except ValueError as exc:
        raise BrowserRequestError(str(exc), reason="conversation_or_project_id_invalid") from exc
    return messages, skill, tool_request, attachments, conversation_id, project_id, custom


def _validate_payload(
    raw: Any,
) -> tuple[list[dict[str, str]], TaskMode, BrowserToolRequest | None, tuple[Any, ...], str | None, str | None, CustomModelSelection | None]:
    messages, skill, tool_request = _validate_payload_parts(raw)
    try:
        attachments = parse_attachments(raw.get("attachments"))
    except AttachmentValidationError as exc:
        raise _attachment_refusal(exc) from exc
    return _finish_payload(
        raw,
        messages=messages,
        skill=skill,
        tool_request=tool_request,
        attachments=attachments,
    )


async def _validate_payload_async(
    raw: Any, *, file_resolver=None,
) -> tuple[list[dict[str, str]], TaskMode, BrowserToolRequest | None, tuple[Any, ...], str | None, str | None, CustomModelSelection | None]:
    """Worker request path: validate with the async isolated parser authority."""

    messages, skill, tool_request = _validate_payload_parts(raw)
    try:
        attachments = await parse_attachments_async(raw.get("attachments"), file_resolver=file_resolver)
    except AttachmentValidationError as exc:
        raise _attachment_refusal(exc) from exc
    return _finish_payload(
        raw,
        messages=messages,
        skill=skill,
        tool_request=tool_request,
        attachments=attachments,
    )


def _apply_b62_model_policy(
    messages: list[dict[str, str]],
    *,
    tier_id: str | None = None,
) -> tuple[str, list[dict[str, str]]]:
    """Resolve browser tier selection without exposing provider/model authority.

    Explicit browser tier ids are resolved server-side through the shared Padiem
    product-tier contract. With no tier field, ordinary chat resolves the
    default product tier; slash-prefixed text is ordinary prompt text.
    """
    try:
        if tier_id is None:
            policy = resolve_model_policy(messages, require_executable=False)
        else:
            # Browser validation owns product identity only. Executability is
            # enforced by B14Client/P01 at the dispatch boundary so mock,
            # projects and other non-model features remain usable while a tier
            # is deliberately HOLD (#3568).
            policy = resolve_tier_policy(messages, tier_id, require_executable=False)
    except ModelPolicyError as exc:
        raise BrowserRequestError(exc.message, reason=exc.code) from exc
    # Preserve validated browser messages verbatim; explicit browser tier
    # selection rides request context and prompt text is never rewritten.
    return policy.model_id, [dict(message) for message in messages]
