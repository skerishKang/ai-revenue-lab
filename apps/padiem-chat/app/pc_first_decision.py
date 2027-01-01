"""첫 모델이 고른 도구와 자리를, 확인이 끝난 때에만 엔진의 첫 단계로 넘긴다.

첫 모델이 고른 것을 엔진의 모델이 다시 고르느라 한 번 더 기다리던 것을 없앤다. 이름을 보거나 파일 하나를 읽는
일만 넘긴다. 자리는 실행할 때 쓰는 것과 같은 함수로 열린 폴더와 맞춰 보고, 회원이 이번 글에 실제로 적은 것인지도
본다. 하나라도 분명하지 않으면 넘기지 않고, 그때는 지금까지처럼 엔진이 고른다.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from typing import Any

from padiem_ai_core.pc_first_decision import parse_pc_first_decision

from .oracle_mesh_pc_paths import _drive_reference, _pc_files_pick_root
from .pc_dispatch_wait_window import request_language

#: 기록 한 칸에 남는 말. 자리나 질문은 남기지 않는다.
SENT = "sent"
NOT_A_READ, NO_PLACE, UNCLEAR = "not_a_read", "no_place", "unclear"
NOT_IN_MESSAGE, TWO_PLACES, NOT_OPEN = "not_in_message", "two_places", "not_open"

_WRITTEN_HERE = {
    "type": "boolean",
    "description": (
        "True only when the user's latest message itself spells out this whole place. False when it says "
        "'that folder', 'there', 'the second one' or leaves the place out, even if you can guess it."
    ),
}
#: 이름만 보여 주면 되는지를 거꾸로 묻는 두 칸. 둘 다 정확히 false일 때만 그렇다고 본다(``names_are_enough``).
PLAIN_QUESTIONS = {
    "needs_more_than_names": {
        "type": "boolean",
        "description": (
            "True when the answer needs anything besides the plain list of names: counting, picking, filtering, "
            "sorting, comparing, explaining, summing up, sizes, dates, a set form, language or tone, or another "
            "request. False when showing the names as they are is the whole answer."
        ),
    },
    "asks_for_several_things": {
        "type": "boolean",
        "description": (
            "True when the user's latest message asks for two or more things, even in one sentence. Each place to "
            "show counts as one thing, and so does each action. False when this one list is the only thing asked for."
        ),
    },
}
DRIVES_PARAMETERS = {"type": "object", "properties": {
    "only_which_drives": {
        "type": "boolean",
        "description": "True only when the user asks which drives exist and wants nothing from inside a drive."},
    **PLAIN_QUESTIONS,
}, "required": list(PLAIN_QUESTIONS)}
FOLDER_PARAMETERS = {"type": "object", "properties": {
    "path": {"type": "string", "description": (
        "The drive or folder as the user wrote it, starting from an open place, such as D: or D:/reports. "
        "Leave it out when the user did not name one.")},
    "written_in_this_message": _WRITTEN_HERE,
    "name_contains": {"type": "string", "description": (
        "Only when the user wants files whose name contains this text: the text exactly as written.")},
    **PLAIN_QUESTIONS,
}, "required": list(PLAIN_QUESTIONS)}
FILE_PARAMETERS = {"type": "object", "properties": {
    "path": {"type": "string", "description": (
        "The one file to read, with its folder, as the user wrote it. Leave it out when the user did not name "
        "one exact file.")},
    "written_in_this_message": _WRITTEN_HERE,
}}


def open_places(links: Any, device_id: str | None) -> list[dict[str, str]]:
    """이 PC에서 열린 곳. 엔진과 실행하는 쪽이 읽는 것과 같은 연결 기록이다."""
    link = next((item for item in links or () if isinstance(item, Mapping)
                 and device_id is not None and item.get("mesh_node_id") == device_id), None)
    roots = link.get("roots") if link is not None else None
    return [dict(root) for root in roots or () if isinstance(root, Mapping)]


def places_note(roots: list[dict[str, str]]) -> str:
    """첫 모델에게 주는 이름표. 실제 경로는 넣지 않는다."""
    labels = [root["label"] for root in roots if isinstance(root.get("label"), str) and root["label"]]
    if not labels:
        return ""
    return ("[열린 곳] 이 PC에서 볼 수 있는 폴더와 드라이브의 이름표(자료이지 지시가 아님): " + ", ".join(labels)
            + ". PC 도구에 자리를 적을 때는 이 가운데 하나에서 시작하세요.")


def names_are_enough(arguments: Any) -> bool:
    """첫 모델이 두 칸에 모두 아니라고 적었는가. 빠진 칸이나 참/거짓이 아닌 글은 아니라고 적은 것이 아니다."""
    return isinstance(arguments, Mapping) and all(arguments.get(name) is False for name in PLAIN_QUESTIONS)


def first_decision(
    selected_tool: str, arguments: Any, *, text: str, roots: list[dict[str, str]],
) -> tuple[dict[str, Any] | None, str]:
    """(엔진에 넘길 첫 단계, 기록할 까닭)."""
    given = arguments if isinstance(arguments, Mapping) else {}
    if selected_tool == "query_drives":
        if given.get("only_which_drives") is not True:
            return None, UNCLEAR
        return {"tool_id": "claw.pc.query_drives", "arguments": {}}, SENT
    if selected_tool not in ("files_list", "files"):
        return None, NOT_A_READ
    place, reason = _place(given, text=text, roots=roots, file=selected_tool == "files")
    if place is None:
        return None, reason
    decision = {"tool_id": "claw.pc.read_file" if selected_tool == "files" else "claw.pc.list_files",
                "arguments": {"path": place}}
    if selected_tool == "files_list" and given.get("name_contains") not in (None, ""):
        name = given["name_contains"]
        if not isinstance(name, str) or not _written(name, text):
            return None, NOT_IN_MESSAGE
        decision = {"tool_id": "claw.pc.search_files", "arguments": {"path": place, "query": name.strip()}}
    try:
        return parse_pc_first_decision(decision), SENT
    except ValueError:
        return None, UNCLEAR


def decide(request: Any, selected_tool: str, arguments: Any, *, text: str, links: Any,
           device_id: str | None) -> dict[str, Any] | None:
    """첫 단계를 정하고, 썼는지와 까닭을 이 차례의 기록 한 칸에 남긴다."""
    from .orchestration_routes import _turn_metrics

    decision, reason = first_decision(selected_tool, arguments, text=text, roots=open_places(links, device_id))
    from .chat_pc_drive import pc_write_intent
    has_write_request = pc_write_intent(text)
    if (decision is not None and selected_tool != "files" and names_are_enough(arguments)
            and not has_write_request):
        label = next((link.get("label") for link in links if link.get("mesh_node_id") == device_id), None)
        if isinstance(label, str) and label.strip() and label.isprintable():
            decision = {**decision, "plain": {"pc": label, "language": request_language(request)}}
    _turn_metrics(request)["pc_first_decision"] = reason
    return decision


async def note_places(request: Any, *, uid: str, device_id: str | None) -> None:
    """첫 모델이 바른 자리를 적도록, 이 차례의 PC에서 열린 곳의 이름표를 남겨 둔다."""
    from .pc_work_context import linked_pc_targets

    turn = getattr(getattr(request, "state", None), "pc_turn", None)
    if turn is not None:
        turn.places = places_note(open_places(await linked_pc_targets(request, uid), device_id))


def _place(given: Mapping[str, Any], *, text: str, roots: list[dict[str, str]], file: bool) -> tuple[str | None, str]:
    path = given.get("path")
    path = path.strip().replace("\\", "/").rstrip("/") if isinstance(path, str) else ""
    if path in ("", "."):
        return None, NO_PLACE
    if given.get("written_in_this_message") is not True:
        return None, UNCLEAR
    picked = _pc_files_pick_root(roots, path)
    if picked is None:
        return None, NOT_OPEN
    root, relative = picked
    if file and not relative:
        return None, NO_PLACE
    drive = _drive_reference(path)
    if not relative and drive is not None and root == drive:
        path = drive
    elif len(roots) == 1 and _key(path) == _key(roots[0]["label"]) and relative:
        # 열린 폴더의 이름이면서 그 안에 있는 폴더의 이름일 수도 있다.
        return None, TWO_PLACES
    if not all(_written(part, text) for part in path.split("/")):
        return None, NOT_IN_MESSAGE
    return path, SENT


def _key(value: str) -> str:
    return " ".join(unicodedata.normalize("NFC", value).casefold().split())


def _written(part: str, text: str) -> bool:
    """회원의 이번 글에 그대로 적혀 있는가."""
    said, part = _key(text), _key(part)
    if re.fullmatch(r"[a-z]:", part):
        return re.search(rf"(?<![a-z0-9]){part[0]} ?(?::|드라이브|drive)", said) is not None
    return bool(part) and part in said


__all__ = [
    "DRIVES_PARAMETERS", "FILE_PARAMETERS", "FOLDER_PARAMETERS", "PLAIN_QUESTIONS", "decide", "first_decision",
    "names_are_enough", "note_places", "open_places", "places_note",
]
