"""Folder rules narrow confirmation after the PC user-evidence check.

This is not device/tool authorization. SEND and external writes never become
delegated file actions; their existing Core confirmation boundary stays separate.
"""
from __future__ import annotations

from collections.abc import Mapping
import re

from padiem_ai_core.pc_delegation import normalize_pc_delegation_path, parse_pc_delegation
from padiem_ai_core.pc_write_formats import (
    suggested_write_label, suggested_write_path, unsupported_write_format_label, write_card_details, write_card_details_for,
)


_OPS = {"claw.pc.write_file": "write", "claw.pc.edit_file": "edit",
        "claw.pc.move_file": "move", "claw.pc.delete_file": "delete",
        "claw.pc.mkdir": "mkdir"}
_PREFIXES = (
    "이 폴더는 사전 위임 밖입니다 — 승인하거나 설정에서 위임을 추가하세요",
    "항상 확인하도록 정한 작업입니다.",
    "위임 설정을 확인하지 못했습니다.",
)
_YES = re.compile(r"^\s*(?:네|예|응|그래|맞아|진행해|해줘|확인|yes|ok|okay|go ahead)[.!。]?\s*$", re.I)


def unsupported_write_question(path: str) -> str:
    """Before the normal save question, offer the Word file in easy words."""
    label = unsupported_write_format_label(path) or "이 형식"
    suggested = suggested_write_path(path)
    return (
        f"`{path}` 파일은 {label} 형식이라 만들 수 없어요. "
        f"대신 `{suggested}` 파일을 {suggested_write_label(path)}로 저장할까요?\n\n"
        + write_card_details(suggested)
    )


def action_question(operation, arguments):
    """The canonical yes/no question for one file action and its exact target."""
    path = arguments.get("path", "")
    if operation == "write" and unsupported_write_format_label(path):
        return unsupported_write_question(path)
    if operation == "move":
        return f"`{path}` 파일을 `{arguments.get('destination', '')}`로 옮길까요?"
    if operation == "mkdir":
        return f"`{path}` 폴더를 만들까요?"
    verb = {"write": "저장할까요", "edit": "이렇게 바꿀까요",
            "delete": "지울까요"}.get(operation, "지울까요")
    question = f"`{path}` 파일을 {verb}?"
    if operation == "write":
        question += write_card_details_for(path)
    return question


def _question(prefix, operation, arguments):
    return prefix + " " + action_question(operation, arguments)


def folder_question(arguments) -> str:
    """Ask about one new folder whose place the owner did not spell out. A yes confirms exactly that place."""
    return _question(_PREFIXES[1], "mkdir", arguments)


def _normal_question(text: str) -> str:
    return text.strip().replace("\r\n", "\n").replace("\\", "/").casefold()


def _same_question(shown: str, expected: str) -> bool:
    shown, expected = _normal_question(shown), _normal_question(expected)
    return shown == expected or shown.startswith(expected + "\n\n")


def confirmed_delegation_action(tool_id, arguments, records) -> bool:
    """An owner's next affirmative turn confirms exactly the shown action.

    There is no pause/resume token or browser-supplied approval bit. Callers
    must still run the first-stage evidence check, including current tool data.
    Path spelling with either slash is the same target; a changed path, target,
    or operation never matches.
    """
    operation = _OPS.get(tool_id)
    if operation is None:
        return False
    last_user = next((i for i in range(len(records) - 1, -1, -1) if records[i].get("role") == "user"), None)
    if last_user is None or not _YES.fullmatch(records[last_user].get("content", "")):
        return False
    before = records[:last_user]
    if not before or before[-1].get("role") != "assistant":
        return False
    shown = before[-1].get("content", "")
    if not isinstance(shown, str):
        return False
    path = arguments.get("path")
    if operation == "write" and unsupported_write_format_label(path):
        return False
    action = action_question(operation, arguments)
    forms = [action, "읽은 자료에 이어 " + action]
    forms.extend(_question(prefix, operation, arguments) for prefix in _PREFIXES)
    if any(_same_question(shown, question) for question in forms):
        return True
    if operation == "write" and isinstance(path, str):
        first_line = shown.strip().splitlines()[0] if shown.strip() else ""
        for original in re.findall(r"`([^`\n]+)`", first_line):
            if not unsupported_write_format_label(original):
                continue
            if (_normal_question(suggested_write_path(original)) == _normal_question(path)
                    and _same_question(shown, unsupported_write_question(original))):
                return True
    return False


def _absolute(path):
    return path.startswith("/") or bool(re.match(r"^[A-Z]:/", path, re.I))


def _resolve(path, context, *, folder=False):
    """Use the signed server's root labels, never an inferred home directory."""
    path = normalize_pc_delegation_path(path)
    if _absolute(path):
        return path
    roots = context.get("delegation_roots") if isinstance(context, Mapping) else None
    if not isinstance(roots, list) or not roots:
        return path
    if any(not isinstance(root, Mapping) or not isinstance(root.get("label"), str)
           or not isinstance(root.get("path"), str) for root in roots):
        raise ValueError("Invalid verified roots")
    label, separator, remainder = path.partition("/")
    named_folder = [root for root in roots if root["label"] == path]
    if folder and len(named_folder) == 1:
        return normalize_pc_delegation_path(named_folder[0]["path"])
    if len(roots) == 1:
        root = roots[0]
        relative = remainder if separator and label == root["label"] else path
    else:
        named = [root for root in roots if root["label"] == label]
        if not separator or len(named) != 1:
            raise ValueError("A folder label is required")
        root, relative = named[0], remainder
    return normalize_pc_delegation_path(root["path"].rstrip("/") + "/" + relative)


def _within(folder, path):
    # Windows paths are case-insensitive. POSIX/unspecified relative paths keep
    # case so one folder cannot silently stand in for a different one.
    if re.match(r"^[A-Z]:/", folder, re.I) or folder.startswith("//"):
        folder, path = folder.casefold(), path.casefold()
    if folder == ".":
        return not _absolute(path)
    return path == folder or path.startswith(folder.rstrip("/") + "/")


class PcActionDelegation:
    def __init__(self, policy=None):
        self.policy = parse_pc_delegation(policy)

    def question(self, tool_id, arguments, *, records, device_id, context=None):
        operation = _OPS.get(tool_id)
        if operation is None:
            return None  # Only the closed local-file actions can be delegated.
        if operation == "write" and unsupported_write_format_label(arguments.get("path")):
            return unsupported_write_question(arguments["path"])
        if confirmed_delegation_action(tool_id, arguments, records):
            return None
        policy = self.policy
        if policy is not None and policy.get("available", True) is False:
            return _question(_PREFIXES[2], operation, arguments)
        if policy is None or not policy["rules"]:
            # 2026-11-11: with no stored rule there is no standing consent for a
            # write, move or delete, so the default is to ask. The owner's next
            # affirmative turn confirms exactly the shown action, the same
            # conversational gate every other path here uses. Reads never reach
            # this method at all (only the closed file mutations are keyed).
            return _question(_PREFIXES[0], operation, arguments)
        context = context or {}
        reported = context.get("device", {}).get("device_id") if isinstance(context.get("device"), Mapping) else None
        if device_id is not None and reported is not None and device_id != reported:
            return _question(_PREFIXES[2], operation, arguments)
        device_id = device_id or reported
        try:
            targets = [_resolve(arguments["path"], context)]
            if operation == "move":
                targets.append(_resolve(arguments["destination"], context))
            matches = []
            for rule in policy["rules"]:
                if rule["enabled"] and rule["device_id"] == device_id and operation in rule["actions"]:
                    matches.append((rule["mode"], _resolve(rule["folder"], context, folder=True)))
        except (KeyError, TypeError, ValueError):
            return _question(_PREFIXES[0], operation, arguments)
        if any(mode == "ask" and _within(folder, target) for mode, folder in matches for target in targets):
            return _question(_PREFIXES[1], operation, arguments)
        if all(any(mode == "allow" and _within(folder, target) for mode, folder in matches) for target in targets):
            return None
        return _question(_PREFIXES[0], operation, arguments)
