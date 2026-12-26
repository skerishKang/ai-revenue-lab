"""PC 작업 범위 안내를 회원 언어로 보여 준다.

저장되는 글은 한국어 그대로다. 옛 대화도 같은 글로 저장돼 있으므로, 보여 줄 때에만 그 글을 알아보고 바꾼다.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .history_constants import PC_SCOPE_NOTICE_LABELS
from .pc_dispatch_wait_window import request_language

ENGLISH_NOTICES = {
    "files_list": "Listing names only. File contents are not read.",
    "files": "Checking the list and contents of the files you asked for.",
    "files_edit": "Editing the text you specified in the file. The original is backed up first.",
    "files_write": (
        "Creating, changing, moving or deleting the files you asked for. The previous contents are backed up first."),
    "query_drives": "Listing drives only.",
    "files_search": (
        "Searching file names in the folder you asked for and its subfolders. File contents are not read."),
    "files_search_contents": "Searching for text in the files you asked about.",
    "files_chunk": "Reading only the part of the file you asked for.",
    "browser": "Doing the web task you asked for in the work browser on the connected PC.",
    "none": "The allowed scope of PC work could not be confirmed.",
}
_BY_STORED_TEXT = {PC_SCOPE_NOTICE_LABELS[scope]: text for scope, text in ENGLISH_NOTICES.items()}


def shown_notice(request: Any, notice: str) -> str:
    """The notice in the member's language; any other text is returned as it is."""
    return _BY_STORED_TEXT.get(notice, notice) if request_language(request) == "en" else notice


def with_shown_notices(request: Any, conversation: Mapping[str, Any]) -> dict[str, Any]:
    """A loaded conversation whose own scope notices read in the member's language."""
    return {**conversation, "messages": [
        {**message, "content": shown_notice(request, message["content"])}
        if message.get("role") == "assistant" and isinstance(message.get("content"), str) else message
        for message in conversation.get("messages") or []]}


__all__ = ["ENGLISH_NOTICES", "shown_notice", "with_shown_notices"]
