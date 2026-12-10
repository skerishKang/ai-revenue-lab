"""#9622/#9723 lovetree_assistant contract and bounded, content-free accounting.

The service never saves a moment or edits a tree. Capture returns prose
separately from field proposals so the caller can apply proposals only after
user review; tree_tidy and intro return bounded JSON proposals the same way.
The ledger stores operational metadata only (task/feature, time, status,
char count); request and model content stay out of the ledger and usage key.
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
LOVETREE_JSON_BUDGET_SECONDS = 60.0  # tier-limit-keep: 3 whole-call budget for the JSON modes (#9723)
LOVETREE_MOMENT_LIMIT = 40  # tier-limit-keep: 3 agreed tidy moment count bound
LOVETREE_MOMENT_TITLE_MAX_CHARS = 100  # tier-limit-keep: 3 agreed moment-title bound
LOVETREE_MOMENT_NOTE_MAX_CHARS = 300  # tier-limit-keep: 3 agreed moment-note bound
LOVETREE_VOCAB_LIMIT = 30  # tier-limit-keep: 3 agreed tag-vocabulary bound
LOVETREE_TAG_PROPOSAL_LIMIT = 5  # tier-limit-keep: 3 server cap on proposed tags per moment
LOVETREE_TAG_PROPOSAL_MAX_CHARS = 24  # tier-limit-keep: 3 server cap on proposed tag length
LOVETREE_INTRO_KIND_LIMIT = 3  # tier-limit-keep: 3 kinds offered per intro call
LOVETREE_INTRO_MOMENT_LIMIT = 20  # tier-limit-keep: 3 agreed intro moment bound
LOVETREE_INTRO_TOP_TAG_LIMIT = 10  # tier-limit-keep: 3 agreed top-tag summary bound
LOVETREE_INTRO_TREE_MAX_CHARS = 300  # tier-limit-keep: 3 tree_intro blurb bound
LOVETREE_INTRO_BOOK_MAX_CHARS = 600  # tier-limit-keep: 3 book_opening blurb bound
LOVETREE_INTRO_SHARE_MAX_CHARS = 80  # tier-limit-keep: 3 share_line blurb bound
_MILLISECONDS_PER_SECOND = 1000  # tier-limit-keep: 3 elapsed-ms ledger unit
LOVETREE_STATUSES = frozenset({"ok", "partial", "unavailable", "limited"})
LOVETREE_MODES = frozenset({"capture", "tree_tidy", "intro"})
LOVETREE_LOCALES = frozenset({"ko", "en", "ja", "th"})
INTRO_KINDS = frozenset({"tree_intro", "book_opening", "share_line"})
INTRO_KIND_MAX_CHARS = {
    "tree_intro": LOVETREE_INTRO_TREE_MAX_CHARS,
    "book_opening": LOVETREE_INTRO_BOOK_MAX_CHARS,
    "share_line": LOVETREE_INTRO_SHARE_MAX_CHARS,
}
_LOCALE_LANGUAGE_NAMES = {"ko": "한국어", "en": "영어", "ja": "일본어", "th": "태국어"}
_CAPTURE_FIELDS = frozenset({"video", "draft", "trees"})
_VIDEO_FIELDS = frozenset({"url", "id", "title", "channel", "start_seconds", "end_seconds"})
_DRAFT_FIELDS = frozenset({"title", "tags", "memo", "tree_id"})
_TIDY_FIELDS = frozenset({"tree", "moments", "vocab", "limits"})
_TIDY_TREE_FIELDS = frozenset({"id", "name"})
_TIDY_MOMENT_FIELDS = frozenset({
    "id", "title", "note", "emotion", "date", "video_title", "channel", "tags",
})
_TIDY_LIMITS_FIELDS = frozenset({"max_tags_per_moment", "tag_max_chars"})
_INTRO_FIELDS = frozenset({"kinds", "tree", "moments"})
_INTRO_TREE_FIELDS = frozenset({"id", "name", "moment_count", "top_tags"})
_INTRO_MOMENT_FIELDS = frozenset({"id", "title", "note", "date", "tags"})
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
    async def record(self, *, feature: str, status: str, elapsed_ms: int,
                     rank: int | None, char_count: int) -> None: ...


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

    async def record(self, *, feature: str, status: str, elapsed_ms: int,
                     rank: int | None, char_count: int):
        self.rows.append({
            "app_id": "lovetree",
            "task": "lovetree_assistant",
            "feature": feature,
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


def _checked_id(value: Any, *, field: str) -> str:
    if not isinstance(value, str):
        raise LovetreeRequestError(
            f"{field} is invalid", field=field, reason="invalid_type")
    if not _ID.fullmatch(value):
        raise LovetreeRequestError(
            f"{field} is invalid", field=field, reason="invalid_value")
    return value


def _checked_count(value: Any, *, maximum: int, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise LovetreeRequestError(
            f"{field} is invalid", field=field, reason="invalid_type")
    if not 0 <= value <= maximum:
        raise LovetreeRequestError(
            f"{field} is invalid", field=field, reason="invalid_value")
    return value


def _optional_text(source: dict[str, Any], name: str, *, maximum: int,
                   field: str, into: dict[str, Any]) -> None:
    if name in source:
        into[name] = _bounded_text(source[name], maximum=maximum, field=field)


def _validate_tidy(value: Any, *, user_hash: str) -> dict[str, Any]:
    tidy = _checked_object(
        value["tidy"], required=("tree", "moments", "vocab", "limits"),
        optional=(), path="tidy", message="tidy fields are invalid")
    tree = _checked_object(
        tidy["tree"], required=("id", "name"), optional=(), path="tidy.tree",
        message="tidy tree fields are invalid")
    limits = _checked_object(
        tidy["limits"], required=("max_tags_per_moment", "tag_max_chars"),
        optional=(), path="tidy.limits", message="tidy limits fields are invalid")
    effective_limits: dict[str, int] = {}
    for name, cap in (("max_tags_per_moment", LOVETREE_TAG_PROPOSAL_LIMIT),
                      ("tag_max_chars", LOVETREE_TAG_PROPOSAL_MAX_CHARS)):
        limit_field = f"tidy.limits.{name}"
        raw_limit = limits[name]
        if isinstance(raw_limit, bool) or not isinstance(raw_limit, int):
            raise LovetreeRequestError(
                f"{limit_field} is invalid", field=limit_field, reason="invalid_type")
        if raw_limit < 1:
            raise LovetreeRequestError(
                f"{limit_field} is invalid", field=limit_field, reason="invalid_value")
        # The server caps always win; a stricter caller limit is honored.
        effective_limits[name] = min(raw_limit, cap)
    moments = tidy["moments"]
    if not isinstance(moments, list):
        raise LovetreeRequestError(
            "tidy moment list is invalid", field="tidy.moments", reason="invalid_type")
    if len(moments) > LOVETREE_MOMENT_LIMIT:
        raise LovetreeRequestError(
            "tidy moment list is invalid", field="tidy.moments", reason="too_many")
    normalized_moments: list[dict[str, Any]] = []
    seen_moments: set[str] = set()
    for index, moment in enumerate(moments):
        moment_path = f"tidy.moments[{index}]"
        _checked_object(
            moment, required=("id", "title", "note"),
            optional=("emotion", "date", "video_title", "channel", "tags"),
            path=moment_path, message="tidy moment fields are invalid")
        moment_id = _checked_id(moment["id"], field=f"{moment_path}.id")
        if moment_id in seen_moments:
            raise LovetreeRequestError(
                "tidy moment id is invalid",
                field=f"{moment_path}.id", reason="invalid_value")
        seen_moments.add(moment_id)
        normalized_moment: dict[str, Any] = {
            "id": moment_id,
            "title": _bounded_text(
                moment["title"], maximum=LOVETREE_MOMENT_TITLE_MAX_CHARS,
                field=f"{moment_path}.title"),
            "note": _bounded_text(
                moment["note"], maximum=LOVETREE_MOMENT_NOTE_MAX_CHARS,
                field=f"{moment_path}.note"),
        }
        _optional_text(moment, "emotion", maximum=LOVETREE_VIDEO_TEXT_MAX_CHARS,
                       field=f"{moment_path}.emotion", into=normalized_moment)
        _optional_text(moment, "date", maximum=LOVETREE_VIDEO_TEXT_MAX_CHARS,
                       field=f"{moment_path}.date", into=normalized_moment)
        _optional_text(moment, "video_title", maximum=LOVETREE_VIDEO_TEXT_MAX_CHARS,
                       field=f"{moment_path}.video_title", into=normalized_moment)
        _optional_text(moment, "channel", maximum=LOVETREE_VIDEO_TEXT_MAX_CHARS,
                       field=f"{moment_path}.channel", into=normalized_moment)
        if "tags" in moment:
            normalized_moment["tags"] = _string_list(
                moment["tags"], limit=LOVETREE_DRAFT_TAG_LIMIT,
                maximum=LOVETREE_CONTEXT_TAG_MAX_CHARS, field=f"{moment_path}.tags")
        normalized_moments.append(normalized_moment)
    normalized: dict[str, Any] = {
        "mode": "tree_tidy",
        "tidy": {
            "tree": {
                "id": _checked_id(tree["id"], field="tidy.tree.id"),
                "name": _required_text(
                    tree["name"], maximum=LOVETREE_TREE_NAME_MAX_CHARS,
                    field="tidy.tree.name"),
            },
            "moments": normalized_moments,
            "vocab": _string_list(
                tidy["vocab"], limit=LOVETREE_VOCAB_LIMIT,
                maximum=LOVETREE_CONTEXT_TAG_MAX_CHARS, field="tidy.vocab"),
            "limits": effective_limits,
        },
        "user_hash": user_hash,
    }
    return normalized


def _validate_intro(value: Any, *, user_hash: str) -> dict[str, Any]:
    intro = _checked_object(
        value["intro"], required=("kinds", "tree", "moments"),
        optional=(), path="intro", message="intro fields are invalid")
    kinds_raw = intro["kinds"]
    if not isinstance(kinds_raw, list):
        raise LovetreeRequestError(
            "intro kinds are invalid", field="intro.kinds", reason="invalid_type")
    if not kinds_raw:
        raise LovetreeRequestError(
            "intro kinds are invalid", field="intro.kinds", reason="invalid_value")
    if len(kinds_raw) > LOVETREE_INTRO_KIND_LIMIT:
        raise LovetreeRequestError(
            "intro kinds are invalid", field="intro.kinds", reason="too_many")
    kinds = _string_list(
        kinds_raw, limit=LOVETREE_INTRO_KIND_LIMIT,
        maximum=LOVETREE_VIDEO_TEXT_MAX_CHARS, field="intro.kinds")
    for index, kind in enumerate(kinds):
        if kind not in INTRO_KINDS:
            raise LovetreeRequestError(
                "intro kind is invalid",
                field=f"intro.kinds[{index}]", reason="invalid_value")
    tree = _checked_object(
        intro["tree"], required=("id", "name", "moment_count", "top_tags"),
        optional=(), path="intro.tree", message="intro tree fields are invalid")
    moments = intro["moments"]
    if not isinstance(moments, list):
        raise LovetreeRequestError(
            "intro moment list is invalid",
            field="intro.moments", reason="invalid_type")
    if len(moments) > LOVETREE_INTRO_MOMENT_LIMIT:
        raise LovetreeRequestError(
            "intro moment list is invalid",
            field="intro.moments", reason="too_many")
    normalized_moments: list[dict[str, Any]] = []
    seen_moments: set[str] = set()
    for index, moment in enumerate(moments):
        moment_path = f"intro.moments[{index}]"
        _checked_object(
            moment, required=("id", "title", "note"), optional=("date", "tags"),
            path=moment_path, message="intro moment fields are invalid")
        moment_id = _checked_id(moment["id"], field=f"{moment_path}.id")
        if moment_id in seen_moments:
            raise LovetreeRequestError(
                "intro moment id is invalid",
                field=f"{moment_path}.id", reason="invalid_value")
        seen_moments.add(moment_id)
        normalized_moment: dict[str, Any] = {
            "id": moment_id,
            "title": _bounded_text(
                moment["title"], maximum=LOVETREE_MOMENT_TITLE_MAX_CHARS,
                field=f"{moment_path}.title"),
            "note": _bounded_text(
                moment["note"], maximum=LOVETREE_MOMENT_NOTE_MAX_CHARS,
                field=f"{moment_path}.note"),
        }
        _optional_text(moment, "date", maximum=LOVETREE_VIDEO_TEXT_MAX_CHARS,
                       field=f"{moment_path}.date", into=normalized_moment)
        if "tags" in moment:
            normalized_moment["tags"] = _string_list(
                moment["tags"], limit=LOVETREE_DRAFT_TAG_LIMIT,
                maximum=LOVETREE_CONTEXT_TAG_MAX_CHARS, field=f"{moment_path}.tags")
        normalized_moments.append(normalized_moment)
    normalized: dict[str, Any] = {
        "mode": "intro",
        "intro": {
            "kinds": kinds,
            "tree": {
                "id": _checked_id(tree["id"], field="intro.tree.id"),
                "name": _required_text(
                    tree["name"], maximum=LOVETREE_TREE_NAME_MAX_CHARS,
                    field="intro.tree.name"),
                "moment_count": _checked_count(
                    tree["moment_count"], maximum=LOVETREE_MOMENT_COUNT_MAX,
                    field="intro.tree.moment_count"),
                "top_tags": _string_list(
                    tree["top_tags"], limit=LOVETREE_INTRO_TOP_TAG_LIMIT,
                    maximum=LOVETREE_CONTEXT_TAG_MAX_CHARS, field="intro.tree.top_tags"),
            },
            "moments": normalized_moments,
        },
        "user_hash": user_hash,
    }
    return normalized


def validate_lovetree_input(value: Any) -> dict[str, Any]:
    reject_private_fields(value)
    _checked_object(
        value, required=("mode", "user_hash"),
        optional=("capture", "messages", "tidy", "intro", "locale"), path="",
        message="lovetree_assistant request fields are invalid")
    locale = value.get("locale")
    if "locale" in value and (not isinstance(locale, str) or locale not in LOVETREE_LOCALES):
        raise LovetreeRequestError(
            "locale is invalid", field="locale", reason="invalid_value")
    if not isinstance(value["mode"], str) or value["mode"] not in LOVETREE_MODES:
        raise LovetreeRequestError(
            "mode is invalid", field="mode", reason="invalid_value")
    user_hash = value["user_hash"]
    if not isinstance(user_hash, str):
        raise LovetreeRequestError(
            "a hashed user id is required",
            field="user_hash", reason="invalid_type")
    if not _USER_HASH.fullmatch(user_hash):
        raise LovetreeRequestError(
            "a hashed user id is required",
            field="user_hash", reason="invalid_value")
    if value["mode"] == "tree_tidy":
        _checked_object(
            value, required=("mode", "tidy", "user_hash"), optional=("locale",),
            path="", message="lovetree_assistant request fields are invalid")
        normalized_tidy = _validate_tidy(value, user_hash=user_hash.lower())
        if "locale" in value:
            normalized_tidy["locale"] = locale
        return normalized_tidy
    if value["mode"] == "intro":
        _checked_object(
            value, required=("mode", "intro", "user_hash"), optional=("locale",),
            path="", message="lovetree_assistant request fields are invalid")
        normalized_intro = _validate_intro(value, user_hash=user_hash.lower())
        if "locale" in value:
            normalized_intro["locale"] = locale
        return normalized_intro
    _checked_object(
        value, required=("mode", "capture", "messages", "user_hash"),
        optional=("locale",), path="",
        message="lovetree_assistant request fields are invalid")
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
    context: dict[str, Any] = {"mode": request["mode"]}
    if request["mode"] == "tree_tidy":
        context["tidy"] = request["tidy"]
    elif request["mode"] == "intro":
        context["intro"] = request["intro"]
    else:
        context["capture"] = request["capture"]
        context["messages"] = request["messages"]
    if request.get("locale") is not None:
        context["locale"] = request["locale"]
    return context


def render_assistant_prompt(request: dict[str, Any]) -> tuple[str, str]:
    if request["mode"] == "tree_tidy":
        instruction = (
            "러브트리 tree_tidy 도우미로 답하세요. 반드시 JSON 객체 하나만 반환하고 "
            "앞뒤 설명이나 코드 묶음을 붙이지 마세요. 형식은 "
            '{"tag_proposals":[{"moment_id":"요청 moments의 id","tags":["태그"]}]} '
            "입니다. moment_id는 요청 moments에 있는 id만 쓰고, 순간당 태그는 "
            "limits.max_tags_per_moment개 이하, 각 태그는 limits.tag_max_chars자 "
            "이하로 짧게 제안하세요. vocab에 있는 표현을 우선하고, 제안할 태그가 "
            "없는 순간은 넣지 마세요. 개인정보나 다른 사람의 자료를 추측하지 마세요."
        )
    elif request["mode"] == "intro":
        instruction = (
            "러브트리 intro 도우미로 답하세요. 반드시 JSON 객체 하나만 반환하고 "
            "앞뒤 설명이나 코드 묶음을 붙이지 마세요. 형식은 "
            '{"blurb_proposals":[{"kind":"요청 kinds 중 하나","text":"소개글"}]} '
            "입니다. 요청한 kinds만 각각 하나씩 쓰고, 글자 수는 tree_intro 300자, "
            "book_opening 600자, share_line 80자를 넘기지 마세요. 주어진 tree와 "
            "moments 안에서만 쓰고 개인정보나 다른 사람의 자료를 추측하지 마세요."
        )
    else:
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
        if request["mode"] == "tree_tidy":
            instruction += f" 태그는 {_LOCALE_LANGUAGE_NAMES[locale]}로 제안하세요."
        elif request["mode"] == "intro":
            instruction += f" text는 {_LOCALE_LANGUAGE_NAMES[locale]}로 작성하세요."
        else:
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


def _unavailable_tidy_answer() -> dict[str, Any]:
    return {"status": "unavailable", "tag_proposals": []}


def _limited_tidy_answer() -> dict[str, Any]:
    return {"status": "limited", "tag_proposals": []}


def _unavailable_intro_answer() -> dict[str, Any]:
    return {"status": "unavailable", "blurb_proposals": []}


def _limited_intro_answer() -> dict[str, Any]:
    return {"status": "limited", "blurb_proposals": []}


def _mode_unavailable_answer(mode: str) -> dict[str, Any]:
    if mode == "tree_tidy":
        return _unavailable_tidy_answer()
    if mode == "intro":
        return _unavailable_intro_answer()
    return _unavailable_answer()


def _mode_limited_answer(mode: str) -> dict[str, Any]:
    if mode == "tree_tidy":
        return _limited_tidy_answer()
    if mode == "intro":
        return _limited_intro_answer()
    return _limited_answer()


def validate_tidy_answer(raw: Any, request: dict[str, Any]) -> dict[str, Any]:
    """Keep only requested moments; cut tags to the effective limits (#9723)."""
    if not isinstance(raw, dict):
        return _unavailable_tidy_answer()
    supplied = raw.get("tag_proposals")
    if not isinstance(supplied, list):
        return _unavailable_tidy_answer()
    limits = request["tidy"]["limits"]
    max_tags = limits["max_tags_per_moment"]
    max_chars = limits["tag_max_chars"]
    allowed_ids = {moment["id"] for moment in request["tidy"]["moments"]}
    completed = True
    proposals: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for entry in supplied:
        if not isinstance(entry, dict):
            completed = False
            continue
        moment_id = entry.get("moment_id")
        if not isinstance(moment_id, str) or moment_id not in allowed_ids \
                or moment_id in seen_ids:
            # Unknown or repeated moment authority is discarded, never repaired.
            completed = False
            continue
        seen_ids.add(moment_id)
        tags = entry.get("tags")
        if not isinstance(tags, list):
            completed = False
            continue
        cleaned: list[str] = []
        for tag in tags:
            if not isinstance(tag, str) or not tag.strip():
                completed = False
                continue
            cleaned_tag = tag.strip()
            if len(cleaned_tag) > max_chars:
                cleaned_tag = cleaned_tag[:max_chars]
                completed = False
            if cleaned_tag in cleaned:
                completed = False
                continue
            cleaned.append(cleaned_tag)
        if len(cleaned) > max_tags:
            cleaned = cleaned[:max_tags]
            completed = False
        if not cleaned:
            completed = False
            continue
        proposals.append({"moment_id": moment_id, "tags": cleaned})
    return {
        "status": "ok" if completed else "partial",
        "tag_proposals": proposals,
    }


def validate_intro_answer(raw: Any, request: dict[str, Any]) -> dict[str, Any]:
    """Keep only requested kinds; over-long text is cut to its bound (#9723)."""
    if not isinstance(raw, dict):
        return _unavailable_intro_answer()
    supplied = raw.get("blurb_proposals")
    if not isinstance(supplied, list):
        return _unavailable_intro_answer()
    requested = list(request["intro"]["kinds"])
    completed = True
    proposals: list[dict[str, Any]] = []
    seen_kinds: set[str] = set()
    for entry in supplied:
        if not isinstance(entry, dict):
            completed = False
            continue
        kind = entry.get("kind")
        if not isinstance(kind, str) or kind not in requested or kind in seen_kinds:
            completed = False
            continue
        seen_kinds.add(kind)
        text = entry.get("text")
        if not isinstance(text, str) or not text.strip():
            completed = False
            continue
        cleaned_text = text.strip()
        cap = INTRO_KIND_MAX_CHARS[kind]
        if len(cleaned_text) > cap:
            cleaned_text = cleaned_text[:cap]
            completed = False
        proposals.append({"kind": kind, "text": cleaned_text})
    if set(requested) - seen_kinds:
        completed = False
    return {
        "status": "ok" if completed else "partial",
        "blurb_proposals": proposals,
    }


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
            return _mode_unavailable_answer(request["mode"])
        try:
            raw = json.loads(candidate)
        except (json.JSONDecodeError, TypeError):
            return _mode_unavailable_answer(request["mode"])
        if request["mode"] == "tree_tidy":
            answer = validate_tidy_answer(raw, request)
        elif request["mode"] == "intro":
            answer = validate_intro_answer(raw, request)
        else:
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
        feature = "capture"
        char_count = 0
        try:
            request = validate_lovetree_input(incoming)
            feature = request["mode"]
            try:
                allowed = await self.ledger.reserve(
                    user_hash=request["user_hash"], day=self.day_factory(), limit=self.daily_limit,
                )
            except Exception:
                # Quota storage failures must fail closed before provider spend.
                logger.warning("lovetree_assistant_usage_unavailable")
                answer = _mode_unavailable_answer(feature)
            else:
                if not allowed:
                    answer = _mode_limited_answer(feature)
                else:
                    try:
                        answer = await self.model.generate(request)
                    except Exception:
                        answer = _mode_unavailable_answer(feature)
            status = answer["status"]
            if status in {"ok", "partial"}:
                rank = answer.get("_rank")
            if feature == "tree_tidy":
                char_count = sum(
                    len(tag) for proposal in answer["tag_proposals"]
                    for tag in proposal["tags"])
                return {
                    "status": status,
                    "rank": rank,
                    "elapsed_ms": max(0, int((self.clock() - started) * _MILLISECONDS_PER_SECOND)),  # tier-limit-keep: 3 nonnegative duration
                    "tag_proposals": answer["tag_proposals"],
                }
            if feature == "intro":
                char_count = sum(
                    len(proposal["text"]) for proposal in answer["blurb_proposals"])
                return {
                    "status": status,
                    "rank": rank,
                    "elapsed_ms": max(0, int((self.clock() - started) * _MILLISECONDS_PER_SECOND)),  # tier-limit-keep: 3 nonnegative duration
                    "blurb_proposals": answer["blurb_proposals"],
                }
            text = answer["text"]
            char_count = len(text)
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
                    feature=feature,
                    status=status,
                    elapsed_ms=max(0, int((self.clock() - started) * _MILLISECONDS_PER_SECOND)),  # tier-limit-keep: 3 nonnegative duration
                    rank=rank,
                    char_count=char_count,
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
