"""Fake grounding services use the same search-decision input as the real one."""
from __future__ import annotations

from padiem_ai_core.search_decision import (
    SearchDecision,
    SearchDisposition,
    decide_search,
)


def decide(messages, *, explicit_search=False, util_scope=None):
    text = next(
        (item.get("content") for item in reversed(messages or ())
         if isinstance(item, dict) and item.get("role") == "user"
         and isinstance(item.get("content"), str)),
        "",
    )
    if explicit_search:
        return SearchDecision(SearchDisposition.MUST_SEARCH, "explicit_search_request", text)
    if util_scope:
        return SearchDecision(SearchDisposition.NO_SEARCH, "document_util_scope", text,
                              evidence_required=False)
    return decide_search(text)


def can_search(messages):
    return True
