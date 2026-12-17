from __future__ import annotations

import base64
import binascii
import os
from dataclasses import dataclass, field
from typing import Any

from padiem_ai_core.tier_limits import MEMBER_LIMITS
from .model_request_tier import current_model_limits

from .binary_documents import (
    BinaryDocumentValidationError,
    parse_binary_document_item,
    parse_binary_document_item_async,
)
from .documents import DocumentAttachment, DocumentValidationError, parse_document_item

# #4379: an attached image carries no PADIEM byte total. The platform
# request limit and the provider limit are the real ceilings. The symbol is
# retained for import compatibility and is no longer enforced.
MAX_IMAGE_BYTES = 1024 * 1024 * 1024
MAX_IMAGE_NAME_CHARS = MEMBER_LIMITS.image_name_chars
ALLOWED_IMAGE_MEDIA_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})


class AttachmentValidationError(ValueError):
    pass


ATTACHMENT_EXPIRED_CODE = "attachment_expired"
ATTACHMENT_EXPIRED_MESSAGE = "첨부 파일 보관 기간이 지나 정리되었습니다. 파일을 다시 올려 주세요."


class AttachmentExpiredError(AttachmentValidationError):
    """#10018 (다): the orphan cleanup has claimed this upload; upload it again."""

    code = ATTACHMENT_EXPIRED_CODE

    def __init__(self, message: str = ATTACHMENT_EXPIRED_MESSAGE) -> None:
        super().__init__(message)


# #261102 다중 첨부: 한 메시지가 운반하는 첨부 항목 개수. 기본 5, 상한 10.
# 1로 두면 기존 단일 첨부 계약과 정확히 같게 동작한다(같은 안내 문구 포함).
DEFAULT_MAX_ATTACHMENTS_PER_MESSAGE = MEMBER_LIMITS.attachment_count
MAX_ATTACHMENTS_PER_MESSAGE_CEILING = MEMBER_LIMITS.attachment_count_ceiling
MAX_ATTACHMENTS_PER_MESSAGE_ENV = "PADIEM_CHAT_MAX_ATTACHMENTS_PER_MESSAGE"
SINGLE_ATTACHMENT_LIMIT_MESSAGE = "현재는 파일을 한 번에 하나만 첨부할 수 있습니다."


def max_attachments_per_message() -> int | None:
    """The configured per-message attachment count, clamped to [1, 10].

    The environment is read at parse time so tests and deployments can change
    the contract without a second configuration surface. An absent, blank or
    unparsable value keeps the default; a value outside the range is clamped,
    never refused, so a misconfiguration cannot disable attachments entirely.
    """

    limits = current_model_limits.get()
    if limits.attachment_count is None:
        return None
    raw = os.environ.get(MAX_ATTACHMENTS_PER_MESSAGE_ENV)
    if raw is None or not str(raw).strip():
        return limits.attachment_count
    try:
        value = int(str(raw).strip())
    except ValueError:
        return limits.attachment_count
    return max(1, min(limits.attachment_count_ceiling, value))


def _attachment_items(raw: Any) -> list[dict[str, Any]]:
    """Validate the attachment wire shape and return its items.

    The count contract lives here and nowhere else: exactly one item is today's
    behaviour and keeps the historical wording, more than the configured limit
    is refused for the whole message (never silently truncated), and every
    element must be an object.
    """

    if raw is None:
        return []
    if not isinstance(raw, list):
        raise AttachmentValidationError("첨부 파일 형식이 올바르지 않습니다.")
    if len(raw) == 0:
        return []
    limit = max_attachments_per_message()
    if limit is not None and len(raw) > limit:
        if limit == 1:
            raise AttachmentValidationError(SINGLE_ATTACHMENT_LIMIT_MESSAGE)
        raise AttachmentValidationError(
            f"메시지 하나에는 파일을 최대 {limit}개까지 첨부할 수 있습니다."
        )
    for item in raw:
        if not isinstance(item, dict):
            raise AttachmentValidationError("첨부 파일 형식이 올바르지 않습니다.")
    return raw


def _matches_magic(media_type: str, data: bytes) -> bool:
    if media_type == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if media_type == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if media_type == "image/webp":
        return len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP"
    return False


def _safe_name(value: Any) -> str:
    if not isinstance(value, str):
        raise AttachmentValidationError("사진 파일 이름 형식이 올바르지 않습니다.")
    cleaned = "".join(ch for ch in value.strip() if ch >= " " and ch != "\x7f")
    if not cleaned:
        raise AttachmentValidationError("사진 파일 이름이 필요합니다.")
    return cleaned[:current_model_limits.get().image_name_chars]


@dataclass(frozen=True, slots=True)
class ImageAttachment:
    name: str
    media_type: str
    base64_data: str = field(default="", repr=False)
    byte_size: int = 0
    binary_data: bytes | None = field(default=None, repr=False)

    @property
    def data_url(self) -> str:
        encoded = base64.b64encode(self.binary_data).decode("ascii") if self.binary_data is not None else self.base64_data
        return f"data:{self.media_type};base64,{encoded}"

    def public_dict(self) -> dict[str, Any]:
        return {
            "type": "image",
            "name": self.name,
            "media_type": self.media_type,
            "byte_size": self.byte_size,
        }


def _parse_image(item: dict[str, Any]) -> ImageAttachment:
    if set(item) == {"type", "name", "media_type", "raw_bytes"}:
        media_type = item.get("media_type")
        if media_type not in ALLOWED_IMAGE_MEDIA_TYPES:
            raise AttachmentValidationError("Unsupported image format")
        name = _safe_name(item.get("name"))
        data = item.get("raw_bytes")
        if not isinstance(data, bytes) or not data or not _matches_magic(media_type, data):
            raise AttachmentValidationError("Invalid image bytes")
        return ImageAttachment(name=name, media_type=media_type, binary_data=data, byte_size=len(data))
    if set(item) != {"type", "name", "media_type", "base64"}:
        raise AttachmentValidationError("지원하지 않는 첨부 파일 항목이 있습니다.")
    media_type = item.get("media_type")
    if media_type not in ALLOWED_IMAGE_MEDIA_TYPES:
        raise AttachmentValidationError("JPEG, PNG, WebP 사진만 첨부할 수 있습니다.")
    name = _safe_name(item.get("name"))
    payload = item.get("base64")
    if not isinstance(payload, str) or not payload:
        raise AttachmentValidationError("사진 데이터가 올바르지 않습니다.")
    try:
        decoded = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise AttachmentValidationError("사진 데이터가 올바르지 않습니다.") from exc
    if not decoded:
        raise AttachmentValidationError("빈 사진은 첨부할 수 없습니다.")
    if not _matches_magic(media_type, decoded):
        raise AttachmentValidationError("사진 형식과 실제 파일 내용이 일치하지 않습니다.")
    return ImageAttachment(name=name, media_type=media_type, base64_data=payload, byte_size=len(decoded))


def _parse_document(item: dict[str, Any]) -> DocumentAttachment:
    has_text = "text" in item
    has_base64 = "base64" in item
    has_raw = "raw_bytes" in item
    if sum((has_text, has_base64, has_raw)) != 1:
        raise AttachmentValidationError("문서는 텍스트 또는 바이너리 데이터 중 하나만 보낼 수 있습니다.")
    if has_text:
        try:
            return parse_document_item(item)
        except DocumentValidationError as exc:
            raise AttachmentValidationError(str(exc)) from exc
    try:
        return parse_binary_document_item(item)
    except BinaryDocumentValidationError as exc:
        raise AttachmentValidationError(str(exc)) from exc


def parse_attachments(raw: Any) -> tuple[ImageAttachment | DocumentAttachment, ...]:
    parsed: list[ImageAttachment | DocumentAttachment] = []
    for item in _attachment_items(raw):
        item_type = item.get("type")
        if item_type == "image":
            parsed.append(_parse_image(item))
        elif item_type == "document":
            parsed.append(_parse_document(item))
        else:
            raise AttachmentValidationError("현재는 사진과 TXT, Markdown, CSV, JSON, PDF, DOCX, PPTX, XLSX 문서만 첨부할 수 있습니다.")
    return tuple(parsed)


async def parse_attachments_async(
    raw: Any, *, file_resolver=None,
) -> tuple[ImageAttachment | DocumentAttachment, ...]:
    """Worker request path: the same grammar with the async binary authority.

    Text and image attachments keep their existing synchronous validation.
    Binary documents go through the trusted async parser authority instead of
    blocking the Worker isolate on a synchronous service call.
    """

    parsed: list[ImageAttachment | DocumentAttachment] = []
    for item in _attachment_items(raw):
        item_type = item.get("type")
        if item_type == "file":
            if file_resolver is None:
                raise AttachmentValidationError("파일 참조를 현재 읽을 수 없습니다.")
            # Each reference resolves through the one existing extraction path
            # (local resumable store, then the COM2 lane). Any single failure —
            # including another account's id — refuses the whole message here,
            # exactly like the single-attachment contract did.
            parsed.append(await file_resolver(item))
        elif item_type == "image":
            parsed.append(_parse_image(item))
        elif item_type == "document":
            has_text = "text" in item
            has_base64 = "base64" in item
            has_raw = "raw_bytes" in item
            if sum((has_text, has_base64, has_raw)) != 1:
                raise AttachmentValidationError("문서는 텍스트 또는 바이너리 데이터 중 하나만 보낼 수 있습니다.")
            if has_text:
                try:
                    parsed.append(parse_document_item(item))
                except DocumentValidationError as exc:
                    raise AttachmentValidationError(str(exc)) from exc
            else:
                try:
                    parsed.append(await parse_binary_document_item_async(item))
                except BinaryDocumentValidationError as exc:
                    raise AttachmentValidationError(str(exc)) from exc
        else:
            raise AttachmentValidationError("현재는 사진과 TXT, Markdown, CSV, JSON, PDF, DOCX, PPTX, XLSX 문서만 첨부할 수 있습니다.")
    return tuple(parsed)


def _single_attachment_item(raw: Any) -> dict[str, Any] | None:
    """Retained single-item view over the multi-item grammar.

    Kept as a module-level helper because callers and tests read it directly;
    the count contract itself moved to ``_attachment_items``.
    """

    items = _attachment_items(raw)
    return items[0] if items else None
