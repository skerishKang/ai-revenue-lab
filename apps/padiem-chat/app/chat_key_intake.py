"""#9864: mask provider-key candidates in chat text before storage or model dispatch.

A pasted key is recognised only the way the existing BYOK lanes already
recognise one: the prefix hints in ``byok_provider_candidate`` plus the
canonical key shape in ``validate_custom_api_key``. An explicit registration
phrase (``등록해 줘`` / ``register``) widens the same shape check to a
digit-bearing token whose provider stays unknown until register-time
verification. Masking reuses ``mask_custom_key`` (first4…last4); the raw
candidate never leaves the caller's request memory through this module.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from starlette.responses import JSONResponse, StreamingResponse

from .byok_client import byok_provider_candidate
from .history import PRODUCT_SCOPE_CHAT
from .byok_credentials import (
    BYOK_MASK_VISIBLE_CHARS,
    CUSTOM_PROVIDERS,
    mask_custom_key,
    validate_custom_api_key,
)

_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._~+\-/=]+")
_LABELLED_RE = re.compile(
    r"(?i)\b(?:api[_ -]?key|access[_ -]?token|refresh[_ -]?token|token|secret|password|authorization)"
    r"\s*[:=]\s*(?:\"([^\"]+)\"|'([^']+)'|(\S+))"
)
_BEARER_RE = re.compile(r"(?i)\bBearer\s+(\S+)")
_REGISTER_PHRASES = ("등록해", "등록해줘", "등록해 줘", "등록해 주세요", "등록해줘요", "register")
_TRAILING_PUNCT = ".,;:!?)]}\"'`"


@dataclass(frozen=True)
class KeyCandidate:
    masked: str
    provider_id: str | None
    provider_display_name: str | None


@dataclass(frozen=True)
class KeyMaskResult:
    masked_text: str
    candidates: tuple[KeyCandidate, ...] = ()


def _valid_key(token: str) -> str | None:
    try:
        return validate_custom_api_key(token)
    except ValueError:
        return None


def _span_token(text: str, start: int, end: int) -> tuple[str, int] | None:
    token = text[start:end].rstrip(_TRAILING_PUNCT)
    valid = _valid_key(token) if token else None
    if valid is None:
        return None
    return valid, start + len(token)


def _candidate_for(token: str, provider_id: str | None) -> KeyCandidate:
    spec = CUSTOM_PROVIDERS.get(provider_id) if provider_id else None
    return KeyCandidate(
        masked=mask_custom_key(
            token[:BYOK_MASK_VISIBLE_CHARS], token[-BYOK_MASK_VISIBLE_CHARS:]
        ),
        provider_id=provider_id,
        provider_display_name=spec.display_name if spec else None,
    )


def mask_chat_key_candidates(text: str) -> KeyMaskResult:
    """Replace every key candidate in ``text`` with its masked edges."""
    if not isinstance(text, str) or not text:
        return KeyMaskResult(masked_text=text if isinstance(text, str) else "")
    explicit = any(phrase in text.lower() for phrase in _REGISTER_PHRASES)
    spans: dict[tuple[int, int], str] = {}

    for match in _LABELLED_RE.finditer(text):
        for group in (1, 2, 3):
            if match.group(group) is not None:
                found = _span_token(text, match.start(group), match.end(group))
                if found:
                    spans[(found[1] - len(found[0]), found[1])] = found[0]
                break
    for match in _BEARER_RE.finditer(text):
        found = _span_token(text, match.start(1), match.end(1))
        if found:
            spans[(found[1] - len(found[0]), found[1])] = found[0]
    for match in _TOKEN_RE.finditer(text):
        found = _span_token(text, match.start(), match.end())
        if not found:
            continue
        token = found[0]
        provider = byok_provider_candidate(token)
        if provider is None and not (explicit and any(ch.isdigit() for ch in token)):
            continue
        spans.setdefault((found[1] - len(token), found[1]), token)

    if not spans:
        return KeyMaskResult(masked_text=text)
    accepted: list[tuple[int, int, str]] = []
    cursor = -1
    for (start, end), token in sorted(spans.items()):
        if start < cursor:
            continue
        accepted.append((start, end, token))
        cursor = end

    parts: list[str] = []
    candidates: list[KeyCandidate] = []
    pos = 0
    for start, end, token in accepted:
        parts.append(text[pos:start])
        candidate = _candidate_for(token, byok_provider_candidate(token))
        candidates.append(candidate)
        parts.append(candidate.masked)
        pos = end
    parts.append(text[pos:])
    return KeyMaskResult(masked_text="".join(parts), candidates=tuple(candidates))


def mask_user_messages(messages: Any) -> tuple[KeyCandidate, ...]:
    """Mask every user message in place; return the newest turn's candidates."""
    latest: tuple[KeyCandidate, ...] = ()
    for item in messages or ():
        if not isinstance(item, dict) or item.get("role") != "user":
            continue
        content = item.get("content")
        if not isinstance(content, str):
            continue
        result = mask_chat_key_candidates(content)
        item["content"] = result.masked_text
        latest = result.candidates
    return latest


KEY_TIERS = ("free", "plus", "pro", "max")


def key_registration_card(
    candidates: tuple[KeyCandidate, ...], *, is_admin: bool = False,
) -> tuple[str, dict]:
    """#9864 card: masked key, provider hint, scope choices, undo path.

    PR2: only a verified administrator is offered the shared/tier choices;
    the server re-checks authority at registration either way.
    """
    first = candidates[0]
    provider_line = (
        f"공급처 후보: {first.provider_display_name}"
        if first.provider_display_name
        else "공급처: 확인되지 않음 (등록할 때 확인합니다)"
    )
    if is_admin:
        scope_line = "쓰는 범위: 나만(BYOK) / 공용 / 등급별 중 고를 수 있습니다."
        rank_line = "순위 위치: 공용·등급별은 해당 등급 순위의 맨 뒤 대체 후보로만 들어갑니다."
    else:
        scope_line = "쓰는 범위: 나만(BYOK)"
        rank_line = "순위 위치: 공용·등급 순위에는 들어가지 않습니다."
    lines = [
        "키 등록 확인",
        f"가린 키: {first.masked}",
        provider_line,
        scope_line,
        rank_line,
        "되돌리는 방법: 설정에서 이 키를 삭제하면 됩니다.",
        "아직 저장되지 않았습니다. 등록 버튼을 눌러야 저장됩니다.",
    ]
    if len(candidates) > 1:  # tier-limit-keep: 2 중복 방지 — 키 후보가 여럿이면 한 번에 하나만 등록하도록 안내
        lines.append(
            f"외 {len(candidates) - 1}개의 키 후보도 가렸습니다. 한 번에 하나씩 등록해 주세요."
        )
    payload = {
        "type": "byok_key_registration",
        "key_masked": first.masked,
        "provider_id": first.provider_id,
        "provider_display_name": first.provider_display_name,
        "scope_options": ["self", "shared", "tier"] if is_admin else ["self"],
        "default_scope": "self",
        "rank_position": "last_fallback" if is_admin else "self_only",
        "undo": "delete_in_settings",
    }
    if is_admin:
        payload["tier_options"] = list(KEY_TIERS)
    return "\n".join(lines), payload


def _sse(event: str, payload: dict[str, Any]) -> bytes:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {data}\n\n".encode("utf-8")


async def chat_key_card_turn(request, messages, uid, conversation_id, project_id, *, stream: bool, timing=None):
    """Mask every key candidate in ``messages`` first. A candidate in the newest
    turn ends the turn with the confirmation card: only the masked exchange is
    stored, nothing is saved as a credential and no model lane runs."""
    candidates = mask_user_messages(messages)
    if not candidates:
        return None
    is_admin = False
    if uid is not None:
        try:
            from .platform_admin_authority import platform_authority_for

            is_admin = await platform_authority_for(request).is_global_model_admin(
                user_id=uid) is True
        except Exception:
            is_admin = False
    card_text, card_payload = key_registration_card(candidates, is_admin=is_admin)
    latest_user = next(
        (m.get("content") for m in reversed(messages or ())
         if isinstance(m, dict) and m.get("role") == "user"), "",
    )
    store = getattr(request.app.state, "history_store", None)
    saved_id = None
    if uid is not None and store is not None and isinstance(latest_user, str) and latest_user:
        extra = {} if project_id is None else {"project_id": project_id}
        try:
            saved_id = await store.append_exchange(
                uid, conversation_id, latest_user, card_text,
                product_scope=PRODUCT_SCOPE_CHAT, **extra,
            )
        except Exception:
            saved_id = None
    if not stream:
        payload: dict[str, Any] = {"answer": card_text, "key_registration_card": card_payload}
        if saved_id is not None:
            payload["conversation_id"] = saved_id
        return JSONResponse(payload)
    done_payload: dict[str, Any] = {"done": True, "key_registration_card": card_payload}
    if saved_id is not None:
        done_payload["conversation_id"] = saved_id

    async def frames():
        try:
            yield _sse("delta", {"delta": card_text})
            yield _sse("done", done_payload)
        finally:
            if timing is not None:
                timing.emit()

    return StreamingResponse(
        frames(), status_code=200, media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-store", "X-Accel-Buffering": "no"},
    )
