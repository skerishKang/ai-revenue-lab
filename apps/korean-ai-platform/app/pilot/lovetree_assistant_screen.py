"""Validated, bounded screen summaries for the LoveTree ask profile."""
from __future__ import annotations

from typing import Any

LOVETREE_SCREEN_ITEM_LIMIT = 30  # tier-limit-keep: 3 agreed visible item bound
LOVETREE_SCREEN_TITLE_MAX_CHARS = 80  # tier-limit-keep: 3 agreed visible title bound
LOVETREE_SCREEN_TAG_LIMIT = 20  # tier-limit-keep: 3 agreed visible tag count
LOVETREE_SCREEN_TAG_MAX_CHARS = 24  # tier-limit-keep: 3 agreed visible tag length
LOVETREE_ASSIST_PROFILE = "lovetree.assist"
LOVETREE_ASSIST_PROFILE_VERSION = "lovetree.assist.v1"
_SCREENS = frozenset({"home", "explore", "shelf", "tree", "board", "book", "map", "moment", "settings", "quickadd", "translate"})


def _screen_alias(value: Any, *, field: str) -> str:
    from .lovetree_assistant import LovetreeRequestError

    if not isinstance(value, str):
        raise LovetreeRequestError("screen alias is invalid", field=field, reason="invalid_type")
    if not value or any(not char.isprintable() or char.isspace() or char in ":/@" for char in value):
        raise LovetreeRequestError("screen alias is invalid", field=field, reason="invalid_value")
    return value


def validate_screen_context(value: Any) -> dict[str, Any]:
    # Import after the contract module is initialized; its privacy and text rules
    # are also used by the existing modes.
    from .lovetree_assistant import LovetreeRequestError, _checked_object, _required_text, _string_list

    context = _checked_object(value, required=("screen", "items", "total", "truncated"),
                              optional=("view", "selected_id", "filters"), path="screen_context",
                              message="screen context fields are invalid")
    if not isinstance(context["screen"], str) or context["screen"] not in _SCREENS:
        raise LovetreeRequestError("screen is invalid", field="screen_context.screen", reason="invalid_value")
    items = context["items"]
    if not isinstance(items, list):
        raise LovetreeRequestError("screen items are invalid", field="screen_context.items", reason="invalid_type")
    if len(items) > LOVETREE_SCREEN_ITEM_LIMIT:
        raise LovetreeRequestError("screen items are invalid", field="screen_context.items", reason="too_many")
    total = context["total"]
    if type(total) is not int or total < len(items):
        raise LovetreeRequestError("screen total is invalid", field="screen_context.total", reason="invalid_value")
    truncated = context["truncated"]
    if type(truncated) is not bool or (total > len(items) and not truncated):
        raise LovetreeRequestError("screen truncated is invalid", field="screen_context.truncated", reason="invalid_value")
    normalized = []
    ids = set()
    for index, value in enumerate(items):
        path = f"screen_context.items[{index}]"
        item = _checked_object(value, required=("type", "id", "title", "tags"), optional=("count",),
                               path=path, message="screen item fields are invalid")
        alias = _screen_alias(item["id"], field=f"{path}.id")
        if alias in ids:
            raise LovetreeRequestError("screen item id is duplicated", field=f"{path}.id", reason="invalid_value")
        ids.add(alias)
        if not isinstance(item["type"], str) or item["type"] not in {"tree", "moment", "entry", "section"}:
            raise LovetreeRequestError("screen item type is invalid", field=f"{path}.type", reason="invalid_value")
        if isinstance(item["title"], str) and len(item["title"]) > LOVETREE_SCREEN_TITLE_MAX_CHARS:
            raise LovetreeRequestError("screen title is invalid", field=f"{path}.title", reason="too_long")
        clean = {"type": item["type"], "id": alias,
                 "title": _required_text(item["title"], maximum=LOVETREE_SCREEN_TITLE_MAX_CHARS, field=f"{path}.title"),
                 "tags": _string_list(item["tags"], limit=LOVETREE_SCREEN_TAG_LIMIT,
                                      maximum=LOVETREE_SCREEN_TAG_MAX_CHARS, field=f"{path}.tags")}
        if "count" in item:
            if type(item["count"]) is not int or item["count"] < 0:
                raise LovetreeRequestError("screen item count is invalid", field=f"{path}.count", reason="invalid_value")
            clean["count"] = item["count"]
        normalized.append(clean)
    result = {"screen": context["screen"], "items": normalized, "total": total, "truncated": truncated}
    if "view" in context:
        view = context["view"]
        if not isinstance(view, str) or not view.strip():
            raise LovetreeRequestError("screen view is invalid", field="screen_context.view", reason="invalid_value")
        result["view"] = view.strip()
    if "selected_id" in context:
        selected = _screen_alias(context["selected_id"], field="screen_context.selected_id")
        if selected not in ids:
            raise LovetreeRequestError("screen selection is invalid", field="screen_context.selected_id", reason="invalid_value")
        result["selected_id"] = selected
    if "filters" in context:
        filters = context["filters"]
        if not isinstance(filters, list) or any(not isinstance(item, str) or not item.strip() for item in filters):
            raise LovetreeRequestError("screen filters are invalid", field="screen_context.filters", reason="invalid_type")
        result["filters"] = [item.strip() for item in filters]
    return result
