"""Read and finish the folder/move plan printed on an A2UI confirm card.

The owner's "네" confirms the exact plan shown on that card. Only the closed
local file actions on the card become steps; anything else stays a question.
"""
from __future__ import annotations

from collections.abc import Mapping
import json
import re

from app.pc_action_harness import _normal, _paths

TOOL_FOR = {
    "write": "claw.pc.write_file", "edit": "claw.pc.edit_file",
    "move": "claw.pc.move_file", "delete": "claw.pc.delete_file",
    "mkdir": "claw.pc.mkdir",
}
_YES = re.compile(r"^\s*(?:(?:네|예)\s*,\s*진행|네|예|응|그래|맞아|진행해|해줘|확인|yes|ok|okay|go ahead)[.!。]?\s*$", re.I)
_VERB = {
    "delete": re.compile(r"(?:지울까요|지워|지우|삭제|\bdelete\b)", re.I),
    "move": re.compile(r"(?:옮길까요|옮겨|옮기|이동|\bmove\b)", re.I),
    "mkdir": re.compile(r"(?:만들까요|만들기|만들|생성|\bmkdir\b)", re.I),
    "edit": re.compile(r"(?:이렇게\s*바꿀까요|바꿀까요|바꿔|고쳐|편집|\bedit\b)", re.I),
    "write": re.compile(r"(?:저장|쓰기|덮어쓰|덮어쓸|작성|\bwrite\b|\boverwrite\b)", re.I),
}
_COUNT = re.compile(r"(?:\d+\s*개|[①-⑳]\s*번)")
_A2UI_BLOCK = re.compile(r"```a2ui\s*[\s\S]*?```")
_FOLDER = re.compile(r"(?<!\S)[`'\"“”‘’]?([^\s`'\"“”‘’:,]+?)[`'\"“”‘’]?\s*폴더")


def _card_text(content: str) -> str | None:
    from app.pc_action_delegation import _confirm_card_text

    return _confirm_card_text(content)


def _folder_names(line: str) -> list[str]:
    if _COUNT.search(line):
        return []
    names = []
    for match in _FOLDER.finditer(line):
        name = match.group(1).strip()
        if not name or name in {"새", "각", "하위", "종류별", "여러", "빈", "대상", "그"} or name[-1].isdigit():
            continue
        names.append(name)
    return names


def _line_actions(line: str) -> list[dict]:
    paths = _paths(line)
    move_word = bool(_VERB["move"].search(line))
    if _VERB["delete"].search(line):
        return [{"op": "delete", "path": path} for path in paths]
    if move_word or (len(paths) >= 2 and ("→" in line or "->" in line)):
        if len(paths) < 2:
            return []
        return [{"op": "move", "path": paths[index], "destination": paths[index + 1]}
                for index in range(0, len(paths) - 1, 2)]
    if _VERB["mkdir"].search(line) or ("폴더" in line and paths and not move_word
                                       and not _VERB["write"].search(line)
                                       and all("." not in p.rsplit("/", 1)[-1].rsplit("\\", 1)[-1] for p in paths)):
        names = paths or _folder_names(line)
        folders = set(_folder_names(line))
        return [{"op": "mkdir", "path": name} for name in names
                if "/" in name or "\\" in name or name in folders]
    if _VERB["edit"].search(line):
        return [{"op": "edit", "path": path} for path in paths]
    if _VERB["write"].search(line):
        return [{"op": "write", "path": path} for path in paths]
    return []


def parse_plan_card(card: str) -> list[dict]:
    actions: list[dict] = []
    seen: set[tuple] = set()
    for raw in card.splitlines():
        for item in _line_actions(raw.strip()):
            key = (item["op"], _normal(item["path"]), _normal(item.get("destination", "")))
            if all(isinstance(value, str) and value.strip() for value in item.values()) and key not in seen:
                seen.add(key)
                actions.append(item)
    return actions


def confirmed_plan_actions(records) -> list[dict] | None:
    """A multi-action plan confirmed by a bare yes right after its shown card."""
    if not records:
        return None
    last_user = next((index for index in range(len(records) - 1, -1, -1)
                      if records[index].get("role") == "user"), None)
    if last_user is None or not _YES.fullmatch(str(records[last_user].get("content", ""))):
        return None
    if last_user == 0 or records[last_user - 1].get("role") != "assistant":
        return None
    shown = records[last_user - 1].get("content", "")
    card = _card_text(shown) if isinstance(shown, str) else None
    if card is None:
        return None
    actions = parse_plan_card(card)
    return actions if len(actions) >= 2 else None


def reissue_plan_actions(records) -> list[dict] | None:
    """A bare yes to a text-only confirm card whose preceding text lists a multi-action plan."""
    if not records:
        return None
    last_user = next((index for index in range(len(records) - 1, -1, -1)
                      if records[index].get("role") == "user"), None)
    if last_user is None or not _YES.fullmatch(str(records[last_user].get("content", ""))):
        return None
    if last_user == 0 or records[last_user - 1].get("role") != "assistant":
        return None
    shown = records[last_user - 1].get("content", "")
    if not isinstance(shown, str):
        return None
    card = _card_text(shown)
    if card is None or parse_plan_card(card):
        return None
    actions = parse_plan_card(_A2UI_BLOCK.sub("", shown))
    return actions if len(actions) >= 2 else None


def reissue_answer(actions: list[dict]) -> str:
    lines = ["다음 계획을 동작 목록으로 다시 적었습니다. 아래 계획대로 진행할까요?"]
    lines += [f"{number}. {action_question(item)}" for number, item in enumerate(actions, 1)]
    payload = {"card": "confirm", "text": "\n".join(lines), "yes": "네, 진행", "no": "아니요"}
    return ("계획 카드에 동작 목록을 넣어 다시 보여 드립니다." + chr(10) + "```a2ui" + chr(10)
            + json.dumps(payload, ensure_ascii=False) + chr(10) + "```")


def action_key(operation: str, path: str, destination: str | None = None) -> tuple:
    return (operation, _normal(path), _normal(destination) if isinstance(destination, str) else "")


def item_key(item: Mapping) -> tuple:
    return action_key(str(item.get("op")), str(item.get("path")),
                      item.get("destination") if isinstance(item.get("destination"), str) else None)


def done_text(done: list[Mapping], *, partial_op: str | None = None) -> str:
    folders = sum(1 for item in done if item.get("op") == "mkdir")
    moves = sum(1 for item in done if item.get("op") == "move")
    folder_part = f"폴더 {folders}개만" if partial_op == "mkdir" else f"폴더 {folders}개를"
    move_part = f"파일 {moves}개만" if partial_op == "move" else f"파일 {moves}개를"
    if folders and moves:
        return f"{folder_part} 만들고 {move_part} 옮겼습니다"
    if folders:
        return f"{folder_part} 만들었습니다"
    if moves:
        return f"{move_part} 옮겼습니다"
    return ""


def action_question(item: Mapping) -> str:
    if item.get("op") == "move":
        return f"`{item.get('path')}` 파일을 `{item.get('destination')}`로 옮길까요?"
    if item.get("op") == "mkdir":
        return f"`{item.get('path')}` 폴더를 만들까요?"
    verb = {"write": "저장할까요", "edit": "이렇게 바꿀까요", "delete": "지울까요"}.get(
        str(item.get("op")), "지울까요")
    return f"`{item.get('path')}` 파일을 {verb}?"


def blocked_answer(item: Mapping, *, outside_plan: bool = False) -> str:
    op = item.get("op")
    if op == "delete":
        lead = "계획에 지우기가 들어 있어 함께 진행하지 않았어요."
    elif op in {"write", "edit"}:
        lead = "계획에 저장이나 덮어쓰기가 들어 있어 함께 진행하지 않았어요."
    elif outside_plan:
        lead = "계획에 없는 동작이라 멈췄어요."
    else:
        lead = "이 동작은 계획에 없어 멈췄어요."
    return lead + " " + action_question(item)


def failed_answer(done: list[Mapping], failed: Mapping, remaining: int) -> str:
    first = done_text(done, partial_op=str(failed.get("op")))
    op = failed.get("op")
    path = failed.get("path")
    if op == "mkdir":
        miss = f"`{path}` 폴더를 만들지 못했습니다."
    elif op == "move":
        miss = f"`{path}` 파일을 옮기지 못했습니다."
    elif op == "edit":
        miss = f"`{path}` 파일을 고치지 못했습니다."
    elif op == "delete":
        miss = f"`{path}` 파일을 지우지 못했습니다."
    else:
        miss = f"`{path}` 파일을 저장하지 못했습니다."
    parts = ([first + "."] if first else []) + [miss]
    if remaining > 0:
        parts.append(f"나머지 {remaining}개는 하지 않았습니다.")
    return " ".join(parts)


def stopped_answer(done: list[Mapping], remaining: int) -> str:
    first = done_text(done)
    if not first:
        return "그만이라고 하셔서 멈췄습니다. 아직 아무것도 바꾸지 않았습니다."
    tail = f" 나머지 {remaining}개는 하지 않았습니다." if remaining > 0 else ""
    return f"그만이라고 하셔서 멈췄습니다. {first}.{tail}"


__all__ = [
    "TOOL_FOR", "action_key", "action_question", "blocked_answer",
    "confirmed_plan_actions", "done_text", "failed_answer", "item_key",
    "parse_plan_card", "reissue_answer", "reissue_plan_actions", "stopped_answer",
]
