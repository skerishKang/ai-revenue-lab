from __future__ import annotations

import base64
import binascii
from copy import deepcopy
from typing import Any, Callable

from app.pilot.catalog import get_catalog_by_id
from app.pilot.errors import ImageModelUnassigned, NoSafeRoute
from padiem_ai_core.tier_limits import MEMBER_LIMITS

# #4379: a pilot image carries no PADIEM byte total. The media type, the
# magic bytes and the base64 shape stay. This symbol is retained for import
# compatibility.
MAX_IMAGE_BYTES = 1024 * 1024 * 1024
_ALLOWED_MEDIA_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})
_DATA_PREFIXES = {media: f"data:{media};base64," for media in _ALLOWED_MEDIA_TYPES}


class MultimodalContractError(ValueError):
    pass


def _matches_magic(media_type: str, data: bytes) -> bool:
    if media_type == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if media_type == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if media_type == "image/webp":
        return len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP"
    return False


def validate_image_data_url(value: Any) -> str:
    if not isinstance(value, str):
        raise MultimodalContractError("image_url.url must be a data URL string")

    media_type = None
    payload = None
    for candidate, prefix in _DATA_PREFIXES.items():
        if value.startswith(prefix):
            media_type = candidate
            payload = value[len(prefix):]
            break
    if media_type is None or payload is None:
        raise MultimodalContractError(
            "image_url.url must be a base64 data URL for JPEG, PNG, or WebP"
        )
    if not payload:
        raise MultimodalContractError("image data must not be empty")
    try:
        decoded = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise MultimodalContractError("image data must be valid base64") from exc
    if not decoded:
        raise MultimodalContractError("image data must not be empty")
    if not _matches_magic(media_type, decoded):
        raise MultimodalContractError("image media type does not match image bytes")
    return f"data:{media_type};base64,{payload}"


def validate_user_multimodal_content(
    content: Any, *, text_chars_limit: int | None = MEMBER_LIMITS.multimodal_text_chars,
) -> list[dict[str, Any]]:
    if not isinstance(content, list) or not 2 <= len(content) <= 4:
        raise MultimodalContractError("multimodal user content must have 2–4 parts")

    normalized: list[dict[str, Any]] = []
    text_count = 0
    image_count = 0
    total_text_chars = 0

    for index, part in enumerate(content):
        if not isinstance(part, dict):
            raise MultimodalContractError(f"multimodal part {index} must be an object")
        part_type = part.get("type")
        if part_type == "text":
            if set(part) != {"type", "text"}:
                raise MultimodalContractError("text part has unsupported fields")
            text = part.get("text")
            if not isinstance(text, str) or not text.strip():
                raise MultimodalContractError("text part must contain non-empty text")
            text = text.strip()
            total_text_chars += len(text)
            if text_chars_limit is not None and total_text_chars > text_chars_limit:
                raise MultimodalContractError(
                    f"multimodal text must not exceed {text_chars_limit} characters")
            text_count += 1
            normalized.append({"type": "text", "text": text})
            continue

        if part_type == "image_url":
            if set(part) != {"type", "image_url"}:
                raise MultimodalContractError("image_url part has unsupported fields")
            image_url = part.get("image_url")
            if not isinstance(image_url, dict) or set(image_url) != {"url"}:
                raise MultimodalContractError("image_url must contain only url")
            safe_url = validate_image_data_url(image_url.get("url"))
            image_count += 1
            if image_count > 1:
                raise MultimodalContractError("only one image is supported per request")
            normalized.append({"type": "image_url", "image_url": {"url": safe_url}})
            continue

        raise MultimodalContractError("unsupported multimodal content part type")

    if text_count < 1:
        raise MultimodalContractError("multimodal user content requires a text part")
    if image_count != 1:
        raise MultimodalContractError("multimodal user content requires exactly one image")
    return normalized


def _prepare_multimodal_raw(raw: Any) -> tuple[Any, dict[int, list[dict[str, Any]]], bool]:
    if not isinstance(raw, dict):
        return raw, {}, False
    messages = raw.get("messages")
    if not isinstance(messages, list):
        return raw, {}, False

    normalized_by_index: dict[int, list[dict[str, Any]]] = {}
    surrogate = deepcopy(raw)
    has_image = False

    for index, message in enumerate(messages):
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        role = message.get("role")
        if role != "user":
            raise MultimodalContractError("only user messages may contain multimodal content")
        normalized = validate_user_multimodal_content(content)
        normalized_by_index[index] = normalized
        has_image = True
        text = "\n".join(
            part["text"] for part in normalized if part.get("type") == "text"
        )
        surrogate["messages"][index] = {"role": "user", "content": text}

    return surrogate, normalized_by_index, has_image


def _image_route_surrogate(gateway_module: Any, surrogate: Any) -> tuple[Any, bool, str | None]:
    """Choose the model an image request runs on, before the body is validated.

    Owner decision 2026-12-17: a request that carries an image follows its
    grade's own image order. A request that names no model takes the order's
    first model. A request that names a model able to read an image keeps it;
    one that names a model unable to read an image is moved to the order's first
    model. An empty order then refuses with ``image_model_unassigned``.

    Returns the surrogate to validate, whether the model was moved, and the
    caller's own model (``None`` when it named none) for the call record.
    A caller credential, an unknown id and a malformed body keep their existing
    answers: the canonical validator reaches them unchanged.
    """
    if not isinstance(surrogate, dict):
        return surrogate, False, None
    from app.pilot.user_credential import has_credential

    if has_credential(surrogate):
        return surrogate, False, None
    raw_model = surrogate.get("model")
    omitted = raw_model is None or (isinstance(raw_model, str) and not raw_model.strip())
    if not omitted and not isinstance(raw_model, str):
        return surrogate, False, None
    b14_opts = gateway_module._validate_b14_options(surrogate.get("business14"))
    declared_tier = b14_opts.get("product_tier")
    if omitted and not declared_tier:
        return surrogate, False, None
    if not omitted:
        named = get_catalog_by_id(raw_model.strip())
        if named is None or "image" in named.capabilities:
            return surrogate, False, None
    from app.pilot.tier_fallback import tier_image_order

    # The same default grade the router and the call record apply.
    image_order = tier_image_order(declared_tier or "free")
    if not image_order:
        raise ImageModelUnassigned()
    moved = dict(surrogate)
    moved["model"] = image_order[0]
    return moved, True, None if omitted else raw_model.strip()


def install_gateway_multimodal_contract(gateway_module: Any) -> None:
    """Wrap the existing gateway validator once, preserving text behavior exactly."""
    if getattr(gateway_module, "_multimodal_contract_installed", False):
        return

    base_validate: Callable[[Any], dict] = gateway_module._validate_body
    invalid_body_cls = gateway_module._InvalidBody

    def _validate_body_with_multimodal(raw: Any) -> dict:
        try:
            surrogate, normalized_by_index, has_image = _prepare_multimodal_raw(raw)
        except MultimodalContractError as exc:
            raise invalid_body_cls(str(exc)) from exc

        if not has_image:
            return base_validate(surrogate)

        surrogate, moved, requested = _image_route_surrogate(gateway_module, surrogate)
        body = base_validate(surrogate)
        if moved:
            # The call record keeps what the caller asked for; body["model"]
            # holds the image model the request now runs on.
            body["requested_model_id"] = requested
        # Internal marker for the router: this request walks the grade's image
        # order, never its text roster.
        body["image_input"] = True

        for index, normalized in normalized_by_index.items():
            body["messages"][index] = {
                "role": "user",
                "content": normalized,
            }

        opts = dict(body.get("business14") or {})
        required = list(opts.get("required_capabilities") or [])
        if "image" not in required:
            required.append("image")
        opts["required_capabilities"] = required
        body["business14"] = opts

        model_id = body["model"]
        catalog_model = get_catalog_by_id(model_id)
        if moved and (catalog_model is None or "image" not in catalog_model.capabilities):
            # The registry refuses an order that names a model unable to read
            # an image; a catalog that no longer serves the first one still
            # answers before any Provider request.
            raise NoSafeRoute(
                reason_code="image_order_model_unavailable",
                message="사진을 읽을 AI 모델을 지금 사용할 수 없습니다.",
                upstream_called=False,
            )
        if catalog_model is None:
            raise invalid_body_cls(
                "multimodal image input is supported only by Business 14 catalog routing"
            )
        if "image" not in catalog_model.capabilities:
            raise NoSafeRoute(
                reason_code="manual_model_capability_mismatch",
                message="선택한 모델은 이미지 입력을 지원하지 않습니다.",
                upstream_called=False,
            )

        return body

    gateway_module._validate_body = _validate_body_with_multimodal
    gateway_module._multimodal_contract_installed = True
