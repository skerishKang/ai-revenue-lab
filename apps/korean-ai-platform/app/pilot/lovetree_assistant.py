"""#9622 lovetree_assistant capture contract and bounded, content-free accounting.

The service never saves a moment or edits a tree. It returns prose separately
from field proposals so the caller can apply proposals only after user review.
The ledger stores operational metadata only; message and capture content stay
out of both the ledger and the usage key.
"""
from __future__ import annotations

import json
import logging
import math
import re
import time
from datetime import datetime, timezone
from typing import Any, Protocol
from urllib.parse import urlsplit

from .scout_draft import (
    SCOUT_ATTEMPT_SECONDS,
    SCOUT_FIRST_BYTE_SECONDS,
    SCOUT_RESPONSE_DEADLINE_SECONDS,
    extract_first_json_object,
)

LOVETREE_FIRST_BYTE_SECONDS = SCOUT_FIRST_BYTE_SECONDS
LOVETREE_ATTEMPT_SECONDS = SCOUT_ATTEMPT_SECONDS
LOVETREE_BUDGET_SECONDS = SCOUT_RESPONSE_DEADLINE_SECONDS
LOVETREE_MESSAGE_TURN_LIMIT = 8  # tier-limit-keep: 3 agreed caller context bound
LOVETREE_MESSAGE_MAX_CHARS = 2000  # tier-limit-keep: 3 agreed per-turn bound
LOVETREE_TREE_LIMIT = 20  # tier-limit-keep: 3 agreed summary count bound
LOVETREE_TREE_TAG_LIMIT = 5  # tier-limit-keep: 3 agreed top-tag count bound
LOVETREE_DAILY_LIMIT_DEFAULT = 20  # tier-limit-keep: 5 common free-member daily setting
LOVETREE_ANSWER_MAX_CHARS = 1200  # tier-limit-keep: 3 short Korean answer bound
LOVETREE_TITLE_MAX_CHARS = 80  # tier-limit-keep: 3 receiving draft-field bound
LOVETREE_TAG_LIMIT = 10  # tier-limit-keep: 3 bounded optional proposal list
LOVETREE_TAG_MAX_CHARS = 50  # tier-limit-keep: 3 receiving proposal-tag bound
LOVETREE_MEMO_MAX_CHARS = 2000  # tier-limit-keep: 3 receiving memo-field bound
LOVETREE_URL_MAX_CHARS = 2048  # tier-limit-keep: 3 receiving video-url bound
LOVETREE_VIDEO_TEXT_MAX_CHARS = 200  # tier-limit-keep: 3 public video metadata bound
LOVETREE_DRAFT_TAG_LIMIT = 50  # tier-limit-keep: 3 current draft context bound
LOVETREE_CONTEXT_TAG_MAX_CHARS = 100  # tier-limit-keep: 3 caller tag-label bound
LOVETREE_DRAFT_MEMO_MAX_CHARS = 4000  # tier-limit-keep: 3 current memo context bound
LOVETREE_MOMENT_COUNT_MAX = 1_000_000  # tier-limit-keep: 3 receiving summary-number bound
LOVETREE_TREE_NAME_MAX_CHARS = 200  # tier-limit-keep: 3 caller tree-summary bound
_MILLISECONDS_PER_SECOND = 1000  # tier-limit-keep: 3 elapsed-ms ledger unit
LOVETREE_STATUSES = frozenset({"ok", "partial", "unavailable", "limited"})
_REQUEST_FIELDS = frozenset({"mode", "capture", "messages", "user_hash"})
_REQUEST_OPTIONAL_FIELDS = frozenset({"locale"})
LOVETREE_LOCALES = frozenset({"ko", "en", "ja", "th"})
_LOCALE_LANGUAGE_NAMES = {"ko": "한국어", "en": "영어", "ja": "일본어", "th": "태국어"}
_CAPTURE_FIELDS = frozenset({"video", "draft", "trees"})
_VIDEO_FIELDS = frozenset({"url", "id", "title", "channel", "start_seconds", "end_seconds"})
_DRAFT_FIELDS = frozenset({"title", "tags", "memo", "tree_id"})
_MESSAGE_FIELDS = frozenset({"role", "content"})
_TREE_FIELDS = frozenset({"id", "name", "tags", "moment_count"})
_PROPOSAL_FIELDS = frozenset({"title", "tags", "memo", "tree_id"})
logger = logging.getLogger("korean-ai-platform.pilot.lovetree-assistant")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$")
_USER_HASH = re.compile(r"^[A-Fa-f0-9]{32,128}$")
_PRIVATE_KEY_PARTS = frozenset({
    "email", "e_mail", "phone", "address", "birth", "birthdate", "password",
    "secret", "credential", "contact", "profile", "recipient", "other_person",
    "other_user", "friend", "friends", "family", "owner_name", "real_name",
})


class LovetreeRequestError(ValueError):
    """A malformed or privacy-crossing request; submitted content is not echoed.

    ``field``/``reason`` optionally name the offending field for the 400
    details payload; submitted values are never echoed either way.
    """

    def __init__(self, message: str, *, field: str | None = None,
                 reason: str | None = None):
        super().__init__(message)
        self.field = field
        self.reason = reason


class LovetreeModelUnavailable(RuntimeError):
    """No free-grade rank produced a usable assistant reply."""


class LovetreeLedger(Protocol):
    async def reserve(self, *, user_hash: str, day: str, limit: int) -> bool: ...
    async def record(self, *, status: str, elapsed_ms: int, rank: int | None,
                     char_count: int) -> None: ...


class InMemoryLovetreeLedger:
    def __init__(self):
        self.rows: list[dict[str, Any]] = []
        self.usage: dict[tuple[str, str], int] = {}

    async def reserve(self, *, user_hash: str, day: str, limit: int) -> bool:
        key = (user_hash, day)
        used = self.usage.get(key, 0)
        if used >= limit:
            return False
        self.usage[key] = used + 1
        return True

    async def record(self, *, status: str, elapsed_ms: int, rank: int | None,
                     char_count: int):
        self.rows.append({
            "app_id": "lovetree",
            "task": "lovetree_assistant",
            "elapsed_ms": elapsed_ms,
            "rank": rank,
            "status": status,
            "char_count": char_count,
        })


def _key_part(value: Any) -> str:
    return value.strip().lower().replace("-", "_").replace(" ", "_") if isinstance(value, str) else ""


def _join_field(path: str, segment: Any) -> str:
    name = segment if isinstance(segment, str) else str(segment)
    return f"{path}.{name}" if path else name


def reject_private_fields(value: Any) -> None:
    """Reject personal/third-party data fields at any nesting depth.

    Field allowlists below provide a second boundary. This explicit recursive
    guard also applies if a future context object gains free-form metadata.
    The offending field name is reported as submitted; its value never is.
    """
    pending: list[tuple[Any, str, bool]] = [(value, "", False)]
    while pending:
        current, path, is_private = pending.pop()
        if is_private:
            raise LovetreeRequestError(
                "personal data fields are not accepted",
                field=path, reason="private_field")
        if isinstance(current, dict):
            for key, child in reversed(list(current.items())):
                part = _key_part(key)
                private = part in _PRIVATE_KEY_PARTS or any(
                    part.endswith(f"_{private_name}")
                    for private_name in _PRIVATE_KEY_PARTS
                )
                pending.append((child, _join_field(path, key), private))
        elif isinstance(current, list):
            for index in range(len(current) - 1, -1, -1):
                pending.append((current[index], f"{path}[{index}]", False))


def _required_text(value: Any, *, maximum: int, field: str) -> str:
    if not isinstance(value, str):
        raise LovetreeRequestError(
            f"{field} is invalid", field=field, reason="invalid_type")
    stripped = value.strip()
    if not stripped:
        raise LovetreeRequestError(
            f"{field} is invalid", field=field, reason="invalid_value")
    if len(stripped) > maximum:
        raise LovetreeRequestError(
            f"{field} is invalid", field=field, reason="too_long")
    return stripped


def _bounded_text(value: Any, *, maximum: int, field: str) -> str:
    if not isinstance(value, str):
        raise LovetreeRequestError(
            f"{field} is invalid", field=field, reason="invalid_type")
    if len(value) > maximum:
        raise LovetreeRequestError(
            f"{field} is invalid", field=field, reason="too_long")
    return value.strip()


def _seconds(value: Any, *, field: str) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LovetreeRequestError(
            f"{field} is invalid", field=field, reason="invalid_type")
    if not math.isfinite(value) or value < 0:
        raise LovetreeRequestError(
            f"{field} is invalid", field=field, reason="invalid_value")
    return value


def _string_list(value: Any, *, limit: int, maximum: int, field: str) -> list[str]:
    if not isinstance(value, list):
        raise LovetreeRequestError(
            f"{field} is invalid", field=field, reason="invalid_type")
    if len(value) > limit:
        raise LovetreeRequestError(
            f"{field} is invalid", field=field, reason="too_many")
    result: list[str] = []
    for index, item in enumerate(value):
        cleaned = _required_text(
            item, maximum=maximum, field=f"{field}[{index}]")
        if cleaned in result:
            raise LovetreeRequestError(
                f"{field} has duplicates",
                field=f"{field}[{index}]", reason="invalid_value")
        result.append(cleaned)
    return result


def _checked_object(value: Any, *, required: tuple[str, ...],
                    optional: tuple[str, ...], path: str,
                    message: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise LovetreeRequestError(
            message, field=path, reason="invalid_type")
    for name in required:
        if name not in value:
            raise LovetreeRequestError(
                message, field=_join_field(path, name), reason="missing")
    allowed = set(required) | set(optional)
    for key in value:
        if key not in allowed:
            raise LovetreeRequestError(
                message, field=_join_field(path, key), reason="unknown_field")
    return value


def validate_lovetree_input(value: Any) -> dict[str, Any]:
    reject_private_fields(value)
    _checked_object(
        value, required=("mode", "capture", "messages", "user_hash"),
        optional=("locale",), path="",
        message="lovetree_assistant request fields are invalid")
    locale = value.get("locale")
    if "locale" in value and (not isinstance(locale, str) or locale not in LOVETREE_LOCALES):
        raise LovetreeRequestError(
            "locale is invalid", field="locale", reason="invalid_value")
    if value["mode"] != "capture":
        # Phase 1 deliberately rejects tree_tidy and intro rather than silently
        # treating them as capture.
        raise LovetreeRequestError(
            "only capture mode is available",
            field="mode", reason="invalid_value")
    user_hash = value["user_hash"]
    if not isinstance(user_hash, str):
        raise LovetreeRequestError(
            "a hashed user id is required",
            field="user_hash", reason="invalid_type")
    if not _USER_HASH.fullmatch(user_hash):
        raise LovetreeRequestError(
            "a hashed user id is required",
            field="user_hash", reason="invalid_value")
    capture = _checked_object(
        value["capture"], required=("video", "draft", "trees"), optional=(),
        path="capture", message="capture fields are invalid")
    video = _checked_object(
        capture["video"],
        required=("url", "id", "title", "channel", "start_seconds", "end_seconds"),
        optional=(), path="capture.video",
        message="capture video fields are invalid")
    url = _required_text(
        video["url"], maximum=LOVETREE_URL_MAX_CHARS, field="capture.video.url")
    parsed_url = urlsplit(url)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        raise LovetreeRequestError(
            "video url is invalid",
            field="capture.video.url", reason="invalid_value")
    normalized_video = {
        "url": url,
        "id": _required_text(video["id"], maximum=LOVETREE_VIDEO_TEXT_MAX_CHARS, field="capture.video.id"),
        "title": _required_text(video["title"], maximum=LOVETREE_VIDEO_TEXT_MAX_CHARS, field="capture.video.title"),
        "channel": _required_text(video["channel"], maximum=LOVETREE_VIDEO_TEXT_MAX_CHARS, field="capture.video.channel"),
        "start_seconds": _seconds(video["start_seconds"], field="capture.video.start_seconds"),
        "end_seconds": _seconds(video["end_seconds"], field="capture.video.end_seconds"),
    }
    if normalized_video["end_seconds"] < normalized_video["start_seconds"]:
        raise LovetreeRequestError(
            "video range is invalid",
            field="capture.video.end_seconds", reason="invalid_value")
    draft = _checked_object(
        capture["draft"], required=("title", "tags", "memo", "tree_id"),
        optional=(), path="capture.draft",
        message="capture draft fields are invalid")
    tree_id = draft["tree_id"]
    if tree_id is not None and not isinstance(tree_id, str):
        raise LovetreeRequestError(
            "draft tree id is invalid",
            field="capture.draft.tree_id", reason="invalid_type")
    normalized_draft = {
        "title": _bounded_text(draft["title"], maximum=LOVETREE_TITLE_MAX_CHARS, field="capture.draft.title"),
        "tags": _string_list(draft["tags"], limit=LOVETREE_DRAFT_TAG_LIMIT,
                             maximum=LOVETREE_CONTEXT_TAG_MAX_CHARS, field="capture.draft.tags"),
        "memo": _bounded_text(draft["memo"], maximum=LOVETREE_DRAFT_MEMO_MAX_CHARS, field="capture.draft.memo"),
        "tree_id": tree_id.strip() if isinstance(tree_id, str) and tree_id.strip() else None,
    }
    if normalized_draft["tree_id"] is not None and not _ID.fullmatch(normalized_draft["tree_id"]):
        raise LovetreeRequestError(
            "draft tree id is invalid",
            field="capture.draft.tree_id", reason="invalid_value")
    trees = capture["trees"]
    if not isinstance(trees, list):
        raise LovetreeRequestError(
            "tree summary list is invalid",
            field="capture.trees", reason="invalid_type")
    if len(trees) > LOVETREE_TREE_LIMIT:
        raise LovetreeRequestError(
            "tree summary list is invalid",
            field="capture.trees", reason="too_many")
    normalized_trees: list[dict[str, Any]] = []
    seen_trees: set[str] = set()
    for index, tree in enumerate(trees):
        tree_path = f"capture.trees[{index}]"
        _checked_object(
            tree, required=("id", "name", "tags", "moment_count"), optional=(),
            path=tree_path, message="tree summary fields are invalid")
        summary_id = tree["id"]
        if not isinstance(summary_id, str):
            raise LovetreeRequestError(
                "tree summary id is invalid",
                field=f"{tree_path}.id", reason="invalid_type")
        if not _ID.fullmatch(summary_id) or summary_id in seen_trees:
            raise LovetreeRequestError(
                "tree summary id is invalid",
                field=f"{tree_path}.id", reason="invalid_value")
        moment_count = tree["moment_count"]
        if isinstance(moment_count, bool) or not isinstance(moment_count, int):
            raise LovetreeRequestError(
                "tree moment count is invalid",
                field=f"{tree_path}.moment_count", reason="invalid_type")
        if not 0 <= moment_count <= LOVETREE_MOMENT_COUNT_MAX:
            raise LovetreeRequestError(
                "tree moment count is invalid",
                field=f"{tree_path}.moment_count", reason="invalid_value")
        seen_trees.add(summary_id)
        normalized_trees.append({
            "id": summary_id,
            "name": _required_text(tree["name"], maximum=LOVETREE_TREE_NAME_MAX_CHARS, field=f"{tree_path}.name"),
            "tags": _string_list(tree["tags"], limit=LOVETREE_TREE_TAG_LIMIT,
                                 maximum=LOVETREE_CONTEXT_TAG_MAX_CHARS, field=f"{tree_path}.tags"),
            "moment_count": moment_count,
        })
    messages = value["messages"]
    if not isinstance(messages, list):
        raise LovetreeRequestError(
            "message turn limit is invalid",
            field="messages", reason="invalid_type")
    if len(messages) > LOVETREE_MESSAGE_TURN_LIMIT:
        raise LovetreeRequestError(
            "message turn limit is invalid",
            field="messages", reason="too_many")
    normalized_messages: list[dict[str, str]] = []
    for index, message in enumerate(messages):
        message_path = f"messages[{index}]"
        _checked_object(
            message, required=("role", "content"), optional=(),
            path=message_path, message="message fields are invalid")
        if not isinstance(message["role"], str) or message["role"] not in {"user", "assistant"}:
            raise LovetreeRequestError(
                "message role is invalid",
                field=f"{message_path}.role", reason="invalid_value")
        normalized_messages.append({
            "role": message["role"],
            "content": _required_text(message["content"], maximum=LOVETREE_MESSAGE_MAX_CHARS,
                                      field=f"{message_path}.content"),
        })
    normalized: dict[str, Any] = {
        "mode": "capture",
        "capture": {
            "video": normalized_video,
            "draft": normalized_draft,
            "trees": normalized_trees,
        },
        "messages": normalized_messages,
        "user_hash": user_hash.lower(),
    }
    if "locale" in value:
        normalized["locale"] = locale
    return normalized


def assistant_prompt_context(request: dict[str, Any]) -> dict[str, Any]:
    """The complete model context; the usage hash is deliberately excluded."""
    context: dict[str, Any] = {
        "mode": request["mode"],
        "capture": request["capture"],
        "messages": request["messages"],
    }
    if request.get("locale") is not None:
        context["locale"] = request["locale"]
    return context


def render_assistant_prompt(request: dict[str, Any]) -> tuple[str, str]:
    instruction = (
        "러브트리 capture 대화 도우미로 답하세요. 반드시 JSON 객체 하나만 반환하고 "
        "앞뒤 설명이나 코드 묶음을 붙이지 마세요. 형식은 "
        '{"text":"한국어 3~5문장","proposals":{"title":"선택","tags":["선택"],'
        '"memo":"선택","tree_id":"선택"}} 입니다. text와 proposals는 독립적이며, '
        "사용자가 검토하기 전에는 어떤 칸도 저장하지 않습니다. proposals의 tree_id는 "
        "요청에 있는 trees의 id 중 하나만 고르고 확신이 없으면 생략하세요. 개인정보나 "
        "다른 사람의 자료를 추측하지 말고, 주어진 capture 맥락 안에서 짧게 답하세요."
    )
    locale = request.get("locale")
    if locale in _LOCALE_LANGUAGE_NAMES:
        instruction += f" text는 {_LOCALE_LANGUAGE_NAMES[locale]}로 작성하세요."
    return (
        instruction,
        json.dumps(assistant_prompt_context(request), ensure_ascii=False, separators=(",", ":")),
    )


def _unavailable_answer() -> dict[str, Any]:
    return {
        "text": "지금은 답변을 만들 수 없습니다. 잠시 후 다시 시도해 주세요.",
        "status": "unavailable",
        "proposals": {},
    }


def _limited_answer() -> dict[str, Any]:
    return {"text": "오늘은 여기까지예요.", "status": "limited", "proposals": {}}


def validate_model_answer(raw: Any, request: dict[str, Any]) -> dict[str, Any]:
    """Rebuild prose and proposals through an allowlist; never echo model extras."""
    if not isinstance(raw, dict):
        return _unavailable_answer()
    text = raw.get("text")
    if not isinstance(text, str) or not text.strip():
        return _unavailable_answer()
    completed = True
    text = text.strip()
    if len(text) > LOVETREE_ANSWER_MAX_CHARS:
        text = text[:LOVETREE_ANSWER_MAX_CHARS]
        completed = False
    supplied = raw.get("proposals")
    if not isinstance(supplied, dict):
        return {"text": text, "status": "partial", "proposals": {}}
    if set(supplied) - _PROPOSAL_FIELDS:
        completed = False
    proposals: dict[str, Any] = {}
    title = supplied.get("title")
    if title is not None:
        if isinstance(title, str) and title.strip() and len(title.strip()) <= LOVETREE_TITLE_MAX_CHARS:
            proposals["title"] = title.strip()
        else:
            completed = False
    tags = supplied.get("tags")
    if tags is not None:
        if not isinstance(tags, list):
            completed = False
        else:
            cleaned_tags: list[str] = []
            for tag in tags:
                if (not isinstance(tag, str) or not tag.strip()
                        or len(tag.strip()) > LOVETREE_TAG_MAX_CHARS or tag.strip() in cleaned_tags):
                    completed = False
                    continue
                cleaned_tags.append(tag.strip())
            if len(cleaned_tags) > LOVETREE_TAG_LIMIT:
                cleaned_tags = cleaned_tags[:LOVETREE_TAG_LIMIT]
                completed = False
            proposals["tags"] = cleaned_tags
    memo = supplied.get("memo")
    if memo is not None:
        if isinstance(memo, str) and len(memo.strip()) <= LOVETREE_MEMO_MAX_CHARS:
            if memo.strip():
                proposals["memo"] = memo.strip()
        else:
            completed = False
    candidate_tree = supplied.get("tree_id")
    if candidate_tree is not None:
        allowed_trees = {tree["id"] for tree in request["capture"]["trees"]}
        if isinstance(candidate_tree, str) and candidate_tree in allowed_trees:
            proposals["tree_id"] = candidate_tree
        else:
            # Unknown tree authority is discarded, never repaired by guessing.
            completed = False
    return {
        "text": text,
        "status": "ok" if completed else "partial",
        "proposals": proposals,
    }


class RankedAssistantText(str):
    """A JSON string carrying request-local rank evidence to the model facade."""

    def __new__(cls, value: str, *, rank: int, attempts: list[dict[str, Any]]):
        instance = super().__new__(cls, value)
        instance.rank = rank
        instance.attempts = [dict(row) for row in attempts]
        return instance


class LovetreeAssistantModel:
    def __init__(self, complete, *, rank_source: Any | None = None):
        self.complete = complete
        self.rank_source = rank_source
        self.last_rank: int | None = None
        self.last_attempts: list[dict[str, Any]] = []

    async def generate(self, request: dict[str, Any]) -> dict[str, Any]:
        system, user = render_assistant_prompt(request)
        text = None
        try:
            text = await self.complete(system=system, user=user)
        finally:
            if hasattr(text, "attempts"):
                self.last_rank = getattr(text, "rank", None)
                self.last_attempts = [dict(row) for row in getattr(text, "attempts", [])]
            elif self.rank_source is not None:
                self.last_rank = getattr(self.rank_source, "last_rank", None)
                self.last_attempts = list(getattr(self.rank_source, "last_attempts", []))
        candidate = extract_first_json_object(text)
        if candidate is None:
            return _unavailable_answer()
        try:
            raw = json.loads(candidate)
        except (json.JSONDecodeError, TypeError):
            return _unavailable_answer()
        answer = validate_model_answer(raw, request)
        # Keep execution evidence on this invocation's result. The model facade
        # is a singleton, so reading its mutable last_rank later would race.
        answer["_rank"] = self.last_rank
        answer["_attempts"] = [dict(row) for row in self.last_attempts]
        return answer


def _utc_day() -> str:
    return datetime.now(timezone.utc).date().isoformat()


class LovetreeAssistantService:
    def __init__(self, model: Any, ledger: LovetreeLedger, *,
                 daily_limit: int = LOVETREE_DAILY_LIMIT_DEFAULT,
                 clock=time.perf_counter, day_factory=_utc_day):
        if isinstance(daily_limit, bool) or not isinstance(daily_limit, int) or daily_limit < 1:
            raise ValueError("lovetree daily limit must be positive")
        self.model = model
        self.ledger = ledger
        self.daily_limit = daily_limit
        self.clock = clock
        self.day_factory = day_factory

    async def assist(self, incoming: Any) -> dict[str, Any]:
        started = self.clock()
        status = "unavailable"
        rank: int | None = None
        text = ""
        try:
            request = validate_lovetree_input(incoming)
            try:
                allowed = await self.ledger.reserve(
                    user_hash=request["user_hash"], day=self.day_factory(), limit=self.daily_limit,
                )
            except Exception:
                # Quota storage failures must fail closed before provider spend.
                logger.warning("lovetree_assistant_usage_unavailable")
                answer = _unavailable_answer()
            else:
                if not allowed:
                    answer = _limited_answer()
                else:
                    try:
                        answer = await self.model.generate(request)
                    except Exception:
                        answer = _unavailable_answer()
            status = answer["status"]
            text = answer["text"]
            if status in {"ok", "partial"}:
                rank = answer.get("_rank")
            return {
                "text": text,
                "status": status,
                "rank": rank,
                "elapsed_ms": max(0, int((self.clock() - started) * _MILLISECONDS_PER_SECOND)),  # tier-limit-keep: 3 nonnegative duration
                "proposals": answer["proposals"],
            }
        finally:
            try:
                await self.ledger.record(
                    status=status,
                    elapsed_ms=max(0, int((self.clock() - started) * _MILLISECONDS_PER_SECOND)),  # tier-limit-keep: 3 nonnegative duration
                    rank=rank,
                    char_count=len(text),
                )
            except Exception:
                # A completed answer must not turn into a broken SSE/500 merely
                # because operational accounting is temporarily unavailable.
                logger.warning("lovetree_assistant_ledger_write_failed")


def validate_service_state(app_state: Any) -> LovetreeAssistantService:
    service = getattr(app_state, "lovetree_assistant_service", None)
    if not isinstance(service, LovetreeAssistantService):
        raise RuntimeError("lovetree_assistant service is not configured")
    return service
