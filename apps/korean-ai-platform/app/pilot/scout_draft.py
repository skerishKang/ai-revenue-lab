"""#9586 lovetree scout_draft: validate public input and draft-only output.

There is deliberately no save/edit method. The cache is a draft reuse store,
not authority for writing back to lovetree. The prompt contains only public
video metadata, the caller's tag candidate catalog and locale. Request ids,
account identifiers, descriptions, chapters and credentials never enter it.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import math
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

SCOUT_RESPONSE_DEADLINE_SECONDS = 40.0  # tier-limit-keep: 3 caller response deadline, background calculation continues
SCOUT_FIRST_BYTE_SECONDS = 10.0  # tier-limit-keep: 3 per-rank first-token bound before advancing
SCOUT_ATTEMPT_SECONDS = 25.0  # tier-limit-keep: 3 per-rank total bound before advancing
SCOUT_MAX_BACKGROUND_JOBS = 4  # tier-limit-keep: 3 서버 보호용 동시 실행 수, 사용량 한도 아님
SCOUT_TITLE_MAX_CHARS = 80  # tier-limit-keep: 3 agreed lovetree input contract, not a usage grade
SCOUT_TAG_CANDIDATE_LIMIT = 50  # tier-limit-keep: 3 agreed request catalog bound
SCOUT_NEW_SUGGESTION_LIMIT = 3  # tier-limit-keep: 3 agreed response bound
SCOUT_EMOTION_LIMIT = 2  # tier-limit-keep: 3 agreed response bound
SCOUT_MAX_CONTEXT_CHARS = 200  # tier-limit-keep: 1 public metadata bound, not usage
SCOUT_TAG_TYPES = frozenset({"singer", "song", "stage"})
SCOUT_STATUSES = frozenset({"ok", "partial", "unavailable"})
SCOUT_REUSE_RETENTION_DAYS = 30  # tier-limit-keep: 3 draft reuse retention before recompute
SCOUT_REUSE_MAX_ITEMS = 50000  # tier-limit-keep: 3 reuse store bound, oldest evicted first
SCOUT_DRAFT_PROMPT_VERSION = "scout-draft-prompt-v1"
SCOUT_REUSE_ENABLED_ENV = "PADIEM_LOVETREE_SCOUT_REUSE_ENABLED"
SCOUT_APP_ID = "lovetree"
_TAG_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,95}$")
_LOCALE = re.compile(r"^[a-z]{2}(?:-[A-Za-z0-9]{2,8})?$")
_REQUEST_FIELDS = frozenset({
    "video", "tag_candidates", "tag_catalog_version", "emotion_choices", "locale",
})
_VIDEO_FIELDS = frozenset({"id", "title", "channel"})
_TAG_FIELDS = frozenset({"key", "type", "label"})


class ScoutRequestError(ValueError):
    """A malformed caller request; never includes submitted content.

    ``field`` names where the input went wrong (for example
    ``tag_candidates[2].type``) and ``reason`` is a short fixed code; both
    are structural only - submitted values never appear in either.
    """

    def __init__(self, message: str, *, field: str = "", reason: str = "bad_type"):
        super().__init__(message)
        self.field = field
        self.reason = reason


class ScoutModelUnavailable(RuntimeError):
    """Every free-grade attempt failed or no safe route was configured."""


class ScoutCache(Protocol):
    async def get(self, key: str) -> dict[str, Any] | None: ...
    async def put(self, key: str, draft: dict[str, Any]) -> None: ...


class ScoutLedger(Protocol):
    async def record(self, *, outcome: str, elapsed_ms: int, rank: int | None = None,
                     attempts: list[dict[str, Any]] | None = None,
                     reused: bool = False) -> None: ...


def scout_reuse_enabled() -> bool:
    """The reuse kill switch; on unless the env value explicitly disables it."""
    raw = os.environ.get(SCOUT_REUSE_ENABLED_ENV, "")
    return str(raw).strip().lower() not in {"0", "false", "no", "off"}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def scout_reuse_key(request: dict[str, Any]) -> str:
    """SHA-256 of the validated request's reuse-relevant material.

    The scout contract has no per-user field (extra keys are rejected and
    the tree choice stays with the lovetree caller), so nothing
    caller-specific is left out. Video title and channel are included
    because the prompt - and therefore the draft - depends on them.
    Only the hash is stored; no request value reaches the reuse store.
    """
    material = {
        "app_id": SCOUT_APP_ID,
        "video_id": request["video"]["id"],
        "video_title": request["video"]["title"],
        "video_channel": request["video"]["channel"],
        "tag_candidates": request["tag_candidates"],
        "tag_catalog_version": request["tag_catalog_version"],
        "emotion_choices": request["emotion_choices"],
        "locale": request["locale"],
        "prompt_version": SCOUT_DRAFT_PROMPT_VERSION,
    }
    encoded = json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class InMemoryScoutCache:
    def __init__(self, *, max_items: int = SCOUT_REUSE_MAX_ITEMS,
                 retention_days: int = SCOUT_REUSE_RETENTION_DAYS, now_factory=None):
        self.values: dict[str, dict[str, Any]] = {}
        self._created_at: dict[str, datetime] = {}
        self.max_items = max(1, int(max_items))  # tier-limit-keep: 3 reuse cap floor, a non-positive cap still keeps one item
        self.retention_days = retention_days
        self._now_factory = now_factory or _utc_now

    def _expired(self, key: str, now: datetime) -> bool:
        created = self._created_at.get(key)
        return created is None or (now - created) >= timedelta(days=self.retention_days)

    def _drop(self, key: str) -> None:
        self.values.pop(key, None)
        self._created_at.pop(key, None)

    async def get(self, key):
        if key not in self.values:
            return None
        if self._expired(key, self._now_factory()):
            self._drop(key)
            return None
        return copy.deepcopy(self.values[key])

    async def put(self, key, draft):
        now = self._now_factory()
        if key in self.values and not self._expired(key, now):
            return  # first finished calculation wins
        self.values[key] = copy.deepcopy(draft)
        self._created_at[key] = now
        for stale in [k for k in list(self.values) if self._expired(k, now)]:
            self._drop(stale)
        while len(self.values) > self.max_items:
            oldest = min(self._created_at, key=lambda k: (self._created_at[k], k))
            self._drop(oldest)


class InMemoryScoutLedger:
    def __init__(self):
        self.rows: list[dict[str, Any]] = []

    async def record(self, *, outcome: str, elapsed_ms: int, rank: int | None = None,
                     attempts: list[dict[str, Any]] | None = None,
                     reused: bool = False):
        self.rows.append({
            "app_id": "lovetree", "task": "scout_draft", "outcome": outcome,
            "elapsed_ms": elapsed_ms, "rank": rank,
            "attempts": [dict(a) for a in attempts] if attempts else [],
            "reused": bool(reused),
        })


def _text(value: Any, *, maximum: int = SCOUT_MAX_CONTEXT_CHARS) -> str:
    if not isinstance(value, str):
        return ""
    value = value.strip()
    return value[:maximum] if len(value) > maximum else value


def _field_mismatch(value: Any, allowed: frozenset, *, prefix: str) -> tuple[str, str] | None:
    """(field, reason) for an object-shape mismatch, naming no submitted keys.

    ``prefix`` is the object path itself ("" at the root, "video" inside
    video). A missing key is named; extra keys are reported against the
    object path so caller-supplied names are never echoed back.
    """
    if not isinstance(value, dict):
        return prefix, "bad_type"
    missing = [name for name in sorted(allowed) if name not in value]
    if missing:
        named = missing[0]
        return (f"{prefix}.{named}" if prefix else named), "missing_field"
    if set(value) != allowed:
        return prefix, "unknown_field"
    return None


def validate_scout_input(value: Any) -> dict[str, Any]:
    fields = _field_mismatch(value, _REQUEST_FIELDS, prefix="")
    if fields is not None:
        raise ScoutRequestError("scout_draft request fields are invalid",
                                field=fields[0], reason=fields[1])
    video = value["video"]
    fields = _field_mismatch(video, _VIDEO_FIELDS, prefix="video")
    if fields is not None:
        raise ScoutRequestError("scout video fields are invalid",
                                field=fields[0], reason=fields[1])
    video_id, title, channel = (_text(video[name]) for name in ("id", "title", "channel"))
    for name, text in (("id", video_id), ("title", title), ("channel", channel)):
        if not text:
            raise ScoutRequestError("scout video identity is required",
                                    field=f"video.{name}", reason="empty")
    candidates = value["tag_candidates"]
    if not isinstance(candidates, list):
        raise ScoutRequestError("scout tag candidate list is invalid",
                                field="tag_candidates", reason="not_a_list")
    if len(candidates) > SCOUT_TAG_CANDIDATE_LIMIT:
        raise ScoutRequestError("scout tag candidate list is invalid",
                                field="tag_candidates", reason="too_many")
    normalized_tags = []
    seen = set()
    for index, row in enumerate(candidates):
        base = f"tag_candidates[{index}]"
        fields = _field_mismatch(row, _TAG_FIELDS, prefix=base)
        if fields is not None:
            raise ScoutRequestError("scout candidate fields are invalid",
                                    field=fields[0], reason=fields[1])
        key = row["key"]
        label = _text(row["label"])
        if not isinstance(key, str) or not _TAG_KEY.fullmatch(key):
            raise ScoutRequestError("scout candidate entry is invalid",
                                    field=f"{base}.key", reason="bad_key")
        if key in seen:
            raise ScoutRequestError("scout candidate entry is invalid",
                                    field=f"{base}.key", reason="duplicate_key")
        if row["type"] not in SCOUT_TAG_TYPES:
            raise ScoutRequestError("scout candidate entry is invalid",
                                    field=f"{base}.type", reason="bad_type")
        if not label:
            raise ScoutRequestError("scout candidate entry is invalid",
                                    field=f"{base}.label", reason="empty_label")
        seen.add(key)
        normalized_tags.append({"key": key, "type": row["type"], "label": label})
    version = _text(value["tag_catalog_version"])
    locale = value["locale"]
    if not version:
        raise ScoutRequestError("scout catalog version or locale is invalid",
                                field="tag_catalog_version", reason="empty")
    if not isinstance(locale, str):
        raise ScoutRequestError("scout catalog version or locale is invalid",
                                field="locale", reason="bad_type")
    if not _LOCALE.fullmatch(locale):
        raise ScoutRequestError("scout catalog version or locale is invalid",
                                field="locale", reason="bad_key")
    choices = value["emotion_choices"]
    if not isinstance(choices, list):
        raise ScoutRequestError("scout emotion choices are invalid",
                                field="emotion_choices", reason="not_a_list")
    if not choices:
        raise ScoutRequestError("scout emotion choices are invalid",
                                field="emotion_choices", reason="empty")
    normalized_choices = []
    for choice in choices:
        choice = _text(choice)
        if not choice:
            raise ScoutRequestError("scout emotion choices are invalid",
                                    field="emotion_choices", reason="empty")
        if choice in normalized_choices:
            raise ScoutRequestError("scout emotion choices are invalid",
                                    field="emotion_choices", reason="duplicate")
        normalized_choices.append(choice)
    return {
        "video": {"id": video_id, "title": title, "channel": channel},
        "tag_candidates": normalized_tags,
        "tag_catalog_version": version,
        "emotion_choices": normalized_choices,
        "locale": locale,
    }


def public_scout_context(request: dict[str, Any]) -> dict[str, Any]:
    """The complete personal-data-free prompt payload; do not add keys ad hoc."""
    return {
        "video": {"title": request["video"]["title"], "channel": request["video"]["channel"]},
        "tag_candidates": request["tag_candidates"],
        "emotion_choices": request["emotion_choices"],
        "locale": request["locale"],
    }


def render_public_prompt(request: dict[str, Any]) -> tuple[str, str]:
    return (
        "Return only a JSON object with title, tags, new_tag_suggestions and emotions. "
        "No explanation before or after the JSON. "
        'Example: {"title":"...","tags":[{"key":"...","confidence":"high"}],'
        '"new_tag_suggestions":["..."],"emotions":["..."]}. '
        "Each tag has key and confidence (high, medium or low). Use only supplied tag keys. "
        "Suggest at most three new tags and at most two supplied emotions. Draft only.",
        json.dumps(public_scout_context(request), ensure_ascii=False, separators=(",", ":")),
    )


def extract_first_json_object(text: Any) -> str | None:
    """First complete JSON object in a reply, unwrapping code fences.

    Providers may wrap the draft in explanatory prose or a fenced code
    block. The first balanced ``{...}`` span is returned verbatim so the
    schema validator decides; prose without an object yields None.
    """
    if not isinstance(text, str):
        return None
    depth = 0
    start = -1
    in_string = False
    escaped = False
    for idx, ch in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            if depth == 0:
                start = idx
            depth += 1
        elif ch == "}":
            if depth == 0:
                continue
            depth -= 1
            if depth == 0 and start >= 0:
                return text[start:idx] + "}"
    return None


def _empty_draft() -> dict[str, Any]:
    return {"title": "", "tags": [], "new_tag_suggestions": [], "emotions": [],
            "status": "unavailable"}


def _confidence(value: Any) -> str | None:
    if isinstance(value, str) and value in {"high", "medium", "low"}:
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if not math.isfinite(value):
            return None
        return "high" if value >= 0.8 else "medium" if value >= 0.5 else "low"
    return None


def validate_model_draft(raw: Any, request: dict[str, Any]) -> dict[str, Any]:
    """Reconstruct the reply allowlist; arbitrary model keys never survive."""
    result = {"title": "", "tags": [], "new_tag_suggestions": [], "emotions": [],
              "status": "partial"}
    if not isinstance(raw, dict):
        return _empty_draft()
    candidate_keys = {row["key"] for row in request["tag_candidates"]}
    completed = True
    title = raw.get("title")
    if isinstance(title, str) and title.strip() and len(title.strip()) <= SCOUT_TITLE_MAX_CHARS:
        cleaned = title.strip()
        result["title"] = cleaned
    elif isinstance(title, str) and title.strip():
        # A degraded title is still useful, but not a fully valid reply.
        result["title"] = title.strip()[:SCOUT_TITLE_MAX_CHARS]
        completed = False
    else:
        # A title-only degraded draft is better than pretending generation succeeded.
        result["title"] = request["video"]["title"][:SCOUT_TITLE_MAX_CHARS]
        completed = False
    keys = raw.get("tags")
    if not isinstance(keys, list):
        completed = False
        keys = []
    seen = set()
    for entry in keys:
        key = entry.get("key") if isinstance(entry, dict) else None
        if not isinstance(key, str) or key not in candidate_keys or key in seen:
            completed = False
            continue
        seen.add(key)
        confidence = entry.get("confidence", entry.get("confidence_score"))
        normalized_confidence = _confidence(confidence)
        if normalized_confidence is None:
            completed = False
            continue
        result["tags"].append({"key": key, "confidence": normalized_confidence})
    suggestions = raw.get("new_tag_suggestions")
    if not isinstance(suggestions, list):
        completed = False
        suggestions = []
    for suggestion in suggestions:
        label = suggestion.get("label") if isinstance(suggestion, dict) else suggestion
        if isinstance(label, str) and label.strip() and len(label.strip()) <= SCOUT_TITLE_MAX_CHARS:
            result["new_tag_suggestions"].append(label.strip())
        else:
            completed = False
    if len(result["new_tag_suggestions"]) > SCOUT_NEW_SUGGESTION_LIMIT:
        completed = False
        result["new_tag_suggestions"] = result["new_tag_suggestions"][:SCOUT_NEW_SUGGESTION_LIMIT]
    emotions = raw.get("emotions")
    if not isinstance(emotions, list):
        completed = False
        emotions = []
    for emotion in emotions:
        if emotion in request["emotion_choices"] and emotion not in result["emotions"]:
            result["emotions"].append(emotion)
        else:
            completed = False
    if len(result["emotions"]) > SCOUT_EMOTION_LIMIT:
        completed = False
        result["emotions"] = result["emotions"][:SCOUT_EMOTION_LIMIT]
    result["status"] = "ok" if completed else "partial"
    return result


def model_response_text(response: Any) -> str:
    """Extract only message text from the supplied OpenAI-compatible response."""
    choices = response.get("choices") if isinstance(response, dict) else None
    if not isinstance(choices, list) or not choices:
        raise ScoutModelUnavailable()
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    if isinstance(content, dict):
        content = content.get("text")
    if not isinstance(content, str) or not content.strip():
        raise ScoutModelUnavailable()
    return content.strip()


@dataclass
class ScoutModel:
    """A provider-neutral facade over the formal B14 model path; ids stay out."""

    complete: Any
    last_rank: int | None = None
    last_attempts: list[dict[str, Any]] | None = None

    async def generate(self, request: dict[str, Any]) -> dict[str, Any]:
        system, user = render_public_prompt(request)
        self.last_rank = None
        self.last_attempts = None
        try:
            text = await self.complete(system=system, user=user)
        finally:
            # The formal client records the answering rank and per-attempt
            # outcomes on itself; copy that snapshot onto this model so the
            # service ledger reads real values instead of the defaults
            # (previously the rank/attempt columns always stayed blank).
            owner = getattr(self.complete, "__self__", None)
            if owner is not None:
                self.last_rank = getattr(owner, "last_rank", None)
                attempts = getattr(owner, "last_attempts", None)
                self.last_attempts = [dict(a) for a in attempts] if attempts else attempts
        candidate = extract_first_json_object(text)
        if candidate is None:
            return _empty_draft()
        try:
            raw = json.loads(candidate)
        except (json.JSONDecodeError, TypeError):
            return _empty_draft()
        return validate_model_draft(raw, request)


class ScoutDraftService:
    def __init__(self, model: Any, cache: ScoutCache, ledger: ScoutLedger,
                 *, deadline_seconds: float = SCOUT_RESPONSE_DEADLINE_SECONDS,
                 max_background_jobs: int = SCOUT_MAX_BACKGROUND_JOBS,
                 clock=time.perf_counter, reuse_enabled: bool | None = None):
        self.model = model
        self.cache = cache
        self.ledger = ledger
        self.deadline_seconds = deadline_seconds
        if max_background_jobs < 1:
            raise ValueError("scout background job cap must be positive")
        self.max_background_jobs = max_background_jobs
        self.clock = clock
        self._reuse_enabled_setting = reuse_enabled
        self._inflight: dict[str, asyncio.Task] = {}
        self._lock = asyncio.Lock()

    def _reuse_active(self) -> bool:
        if self._reuse_enabled_setting is not None:
            return self._reuse_enabled_setting
        return scout_reuse_enabled()

    async def draft(self, incoming: Any) -> dict[str, Any]:
        started = self.clock()
        outcome = "unavailable"
        rank: int | None = None
        attempts_snapshot: list[dict[str, Any]] | None = None
        reused = False
        try:
            request = validate_scout_input(incoming)
            key = scout_reuse_key(request)
            if self._reuse_active():
                try:
                    reusable = await self.cache.get(key)
                except Exception:
                    reusable = None  # a cache fault degrades to a model call
                if reusable is not None:
                    reused = True
                    outcome = reusable["status"]
                    answer = dict(reusable)
                    answer["reused"] = True
                    return answer
            async with self._lock:
                task = self._inflight.get(key)
                if task is None:
                    if len(self._inflight) >= self.max_background_jobs:
                        return _empty_draft()
                    task = asyncio.create_task(self._calculate_and_reuse(request, key))
                    self._inflight[key] = task
            try:
                answer, rank, attempts_snapshot = await asyncio.wait_for(
                    asyncio.shield(task), self.deadline_seconds,
                )
                outcome = answer["status"]
                return answer
            except TimeoutError:
                # The shielded shared task still stores after this early reply;
                # record whatever attempts the model has completed so far.
                rank = getattr(self.model, "last_rank", None)
                current = getattr(self.model, "last_attempts", None)
                attempts_snapshot = [dict(a) for a in current] if current else None
                return _empty_draft()
        finally:
            elapsed = max(0, int((self.clock() - started) * 1000))
            await self.ledger.record(outcome=outcome, elapsed_ms=elapsed, rank=rank,
                                     attempts=attempts_snapshot, reused=reused)

    async def _calculate_and_reuse(self, request, key):
        try:
            try:
                answer = await self.model.generate(request)
            except Exception:
                answer = _empty_draft()
            # Snapshot the model's rank/attempts for this calculation now,
            # before cache work or another request can overwrite them.
            rank = getattr(self.model, "last_rank", None)
            current = getattr(self.model, "last_attempts", None)
            attempts_snapshot = [dict(a) for a in current] if current else None
            if answer["status"] == "ok" and self._reuse_active():
                try:
                    await self.cache.put(key, answer)
                except Exception:
                    pass  # losing one reuse entry never fails the draft
            return answer, rank, attempts_snapshot
        finally:
            async with self._lock:
                if self._inflight.get(key) is asyncio.current_task():
                    self._inflight.pop(key, None)


def validate_service_state(app_state: Any) -> ScoutDraftService:
    service = getattr(app_state, "scout_draft_service", None)
    if not isinstance(service, ScoutDraftService):
        raise RuntimeError("scout_draft service is not configured")
    return service
