"""Phone/PC file-target words and phone link helpers for the Chat lane.

A phone is a file target, never a PC execution target. These helpers keep the
spoken target decision in one place so the PC-only lane stays unchanged while
"my phone" and an unspecified choice between a connected PC and phone are
answered explicitly.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

PHONE_NOT_CONNECTED_TEXTS = {
    "ko": "이 계정에 연결된 휴대폰이 없어요. 휴대폰 커넥터를 켜고 내 컴퓨터에서 연결하면 할 수 있어요.",
    "en": (
        "No phone is connected to this account. Turn on the phone connector "
        "and connect it from My Computer to do this."
    ),
}

_PHONE_SPEECH = re.compile(
    r"(?:휴대폰|핸드폰|스마트폰|(?<![가-힣A-Za-z])폰(?!트)|(?<![A-Za-z])phone(?![A-Za-z]))",
    re.IGNORECASE,
)
_PC_SPEECH = re.compile(
    r"(?:내\s*PC|(?<![A-Za-z])PC(?![A-Za-z])|컴퓨터|데스크톱|노트북|데스크탑"
    r"|바탕화면|\b(?:computer|desktop|laptop)\b)",
    re.IGNORECASE,
)


def says_phone(text: Any) -> bool:
    return isinstance(text, str) and bool(_PHONE_SPEECH.search(text))


def says_pc(text: Any) -> bool:
    return isinstance(text, str) and bool(_PC_SPEECH.search(text))


def phone_not_connected_text(request: Any = None, *, language: str | None = None) -> str:
    if language not in ("ko", "en"):
        from .pc_dispatch_wait_window import request_language

        language = request_language(request)
    return PHONE_NOT_CONNECTED_TEXTS.get(language, PHONE_NOT_CONNECTED_TEXTS["ko"])


def _live_link(link: Any) -> bool:
    if not isinstance(link, Mapping):
        return False
    if link.get("state") not in (None, "active"):
        return False
    if link.get("paused") or link.get("paused_at") or link.get("superseded_at"):
        return False
    return True


def is_phone_link(link: Any) -> bool:
    return _live_link(link) and link.get("device_kind") == "phone"


def is_pc_link(link: Any) -> bool:
    return _live_link(link) and link.get("device_kind") in (None, "", "pc")


def phone_links(links: Any) -> list[Mapping[str, Any]]:
    return [link for link in (links or ()) if is_phone_link(link)]


def pc_links(links: Any) -> list[Mapping[str, Any]]:
    return [link for link in (links or ()) if is_pc_link(link)]


def find_link(links: Any, device_id: str | None) -> Mapping[str, Any] | None:
    if not isinstance(device_id, str) or not device_id:
        return None
    return next((link for link in (links or ()) if isinstance(link, Mapping)
                 and link.get("mesh_node_id") == device_id), None)


def device_kind_choice(links: Any, text: Any) -> tuple[str, list[Mapping[str, Any]]]:
    """Which kind of linked device the turn names, or ``ambiguous`` when both exist unnamed."""
    phones, pcs = phone_links(links), pc_links(links)
    phone_said, pc_said = says_phone(text), says_pc(text)
    if phone_said and not pc_said:
        if not phones:
            return "phone_missing", []
        return "phone", phones
    if pc_said and not phone_said:
        if not pcs:
            return "pc_missing", []
        return "pc", pcs
    if phone_said and pc_said:
        return "ambiguous", [*pcs, *phones]
    if phones and pcs:
        return "ambiguous", [*pcs, *phones]
    if phones:
        return "phone", phones
    if pcs:
        return "pc", pcs
    return "none", []


def has_active_phone(links: Any) -> bool:
    return bool(phone_links(links))


def link_ids(links: Sequence[Mapping[str, Any]]) -> list[str]:
    return [link["mesh_node_id"] for link in links
            if isinstance(link.get("mesh_node_id"), str)]


__all__ = [
    "PHONE_NOT_CONNECTED_TEXTS", "device_kind_choice", "find_link",
    "has_active_phone", "is_pc_link", "is_phone_link", "link_ids",
    "pc_links", "phone_links", "phone_not_connected_text", "says_pc",
    "says_phone",
]
