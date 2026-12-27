"""Where each chat attachment of one save request goes on the PC.

One attachment keeps the plain rule: the path the owner wrote, else the folder
they named, else the original name. Several attachments are planned together,
because a name chosen for one of them must never overwrite another.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from .mcp_pc_attachment import pick_attachment_root

NEED_PATH = "need_path"
NEED_NAMES = "need_names"

ATTACHMENT_SAVE_ANSWER_NEED_PATH = (
    "PC에 저장하지 못했어요. 등록된 폴더 안의 저장할 경로를 함께 알려 주세요."
)
ATTACHMENT_SAVE_ANSWER_NEED_NAMES = (
    "첨부들이 같은 파일 이름으로 겹쳐서 아직 저장하지 않았어요. 이름을 어떻게 할까요? "
    "첨부한 순서대로 파일 이름을 하나씩 적어서 첨부와 함께 다시 보내 주세요."
)
_EXT = r"\.(?:txt|md|csv|json|pdf|docx|pptx|xlsx|hwpx|png|jpg|jpeg|webp)"
_PATH_QUOTED = re.compile(r"[\"'“”‘’]([^\"'“”‘’\r\n]{1,240})[\"'“”‘’]")
_PATH_WINDOWS = re.compile(r"([A-Za-z]:[\\/][^\s\"'<>|]{1,240})")
_PATH_EXT = re.compile(r"([^\s\"'<>|/\\]{1,120}" + _EXT + ")", re.IGNORECASE)
_NAMED_FILE = re.compile(r"[^\s\"'<>|,]+?" + _EXT, re.IGNORECASE)
_ENDS_WITH_EXT = re.compile(_EXT + r"\Z", re.IGNORECASE)
_UP_TO_EXT = re.compile(r"(.*" + _EXT + r")[^A-Za-z0-9.\\/]*\Z", re.IGNORECASE)
_HANGUL_TAIL = re.compile(r"[\uac00-\ud7a3]+\Z")
_FILE_PARTICLE = re.compile(
    r"(?P<file>" + _EXT + r")(?P<tail>[\uac00-\ud7a3]+)\Z", re.IGNORECASE)


def _root_labels(roots: Any) -> list[str]:
    return [
        str(root.get("label")) for root in (roots or ())
        if isinstance(root, Mapping) and isinstance(root.get("label"), str)
        and root.get("label")
    ]


def _overlaps(position: int, spans: Sequence[tuple[int, int]]) -> bool:
    return any(start <= position < end for start, end in spans)


def _join_folder(folder: str, name: str) -> str:
    sep = "\\" if "\\" in folder else "/"
    return folder.rstrip("\\/") + sep + name


def _written_new_names(user_text: str, spans: Sequence[tuple[int, int]]) -> list[str]:
    """File names with an extension written outside the named path spans."""
    names: list[str] = []
    for match in _PATH_EXT.finditer(user_text):
        if _overlaps(match.start(), spans):
            continue
        value = match.group(1).strip()
        if value not in names:
            names.append(value)
    return names


def _root_particle_folder(value: str, roots: Any) -> str | None:
    """Approved root before a trailing Korean particle, or None.

    Only an exact root prefix followed by Hangul is decisive, so a real folder
    whose name ends in that syllable is never cut by a blanket rule.
    """
    text = value.replace("\\", "/")
    for root in (roots or ()):
        if not isinstance(root, Mapping):
            continue
        raw = root.get("path")
        if not isinstance(raw, str) or not raw:
            continue
        base = raw.replace("\\", "/").rstrip("/")
        if base and text.casefold().startswith(base.casefold()):
            tail = text[len(base):]
            if tail and _HANGUL_TAIL.fullmatch(tail):
                return value[:len(value) - len(tail)]
    return None


def _placed(roots: Any, candidate: str) -> tuple[str, str] | None:
    picked = pick_attachment_root(roots, candidate)
    if picked is None:
        return None
    root, relative = picked
    if not relative or relative in (".", ""):
        return None
    return str(root), str(relative)


def _pick_attachment_path(roots: Any, user_text: str, default_name: str) -> str | None:
    quoted = [(m.start(), m.end(), m.group(1).strip())
              for m in _PATH_QUOTED.finditer(user_text)]
    quoted_spans = [(start, end) for start, end, _ in quoted]
    windows = [(m.start(), m.end(), m.group(1).strip())
               for m in _PATH_WINDOWS.finditer(user_text)
               if not _overlaps(m.start(), quoted_spans)]
    spans = [*quoted_spans, *((start, end) for start, end, _ in windows)]

    for _start, _end, value in quoted:
        if _placed(roots, value) is not None:
            return value
    name_written, *other_names = _written_new_names(user_text, spans) or [""]
    for _start, _end, value in windows:
        folder = _root_particle_folder(value, roots)
        if folder is not None:
            if other_names:
                return None
            chosen = _join_folder(folder, name_written or default_name)
            return chosen if _placed(roots, chosen) is not None else None
        trimmed = _FILE_PARTICLE.search(value)
        if trimmed is not None:
            candidate = value.removesuffix(trimmed.group("tail"))
            if _placed(roots, candidate) is not None:
                return candidate
        if _HANGUL_TAIL.search(value) and name_written:
            # A folder whose real name ends in that Hangul and the same folder
            # with a particle attached are both possible. Ask instead of guessing.
            return None
        if _placed(roots, value) is not None:
            return value
    for _start, _end, value in quoted:
        if _placed(roots, value) is None and name_written and not other_names:
            chosen = _join_folder(value, name_written)
            if _placed(roots, chosen) is not None:
                return chosen
    labels = [label for label in _root_labels(roots) if label in user_text]
    if name_written and labels:
        if not other_names and len(labels) == 1:
            chosen = _join_folder(labels[0], name_written)
            if _placed(roots, chosen) is not None:
                return chosen
        return None
    for label in labels:
        chosen = label + "/" + default_name
        if _placed(roots, chosen) is not None:
            return chosen
    return default_name if _placed(roots, default_name) is not None else None


def _written_values(user_text: str, names: Sequence[str]) -> list[str]:
    """Every file or folder the owner wrote, in the order it appears."""
    found: list[tuple[int, str]] = []
    text = user_text

    def take(pattern: re.Pattern[str], group: int) -> None:
        nonlocal text
        for match in pattern.finditer(text):
            value = match.group(group).strip()
            if value:
                found.append((match.start(), value))
        text = pattern.sub(lambda match: " " * len(match.group(0)), text)

    take(_PATH_QUOTED, 1)
    take(_PATH_WINDOWS, 1)
    for name in sorted(set(names), key=len, reverse=True):
        take(re.compile(r"(?:[^\s\"'<>|,]+[\\/])?" + re.escape(name)), 0)
    take(_NAMED_FILE, 0)
    values: list[str] = []
    for _position, value in sorted(found):
        cut = _UP_TO_EXT.match(value)
        values.append(cut.group(1) if cut is not None else value)
    return values


def _base_name(value: str) -> str:
    return value.replace("\\", "/").rsplit("/", 1)[-1].strip()


def _same_text(value: str) -> str:
    return value.replace("\\", "/").strip().casefold()


def _in_folder(roots: Any, user_text: str, folder: str | None, name: str) -> str | None:
    """``name`` inside the one folder this request talks about."""
    labels = [label for label in _root_labels(roots) if label in user_text]
    # A label that is only part of a longer named label was not named itself.
    labels = [label for label in labels
              if not any(label != other and label in other for other in labels)]
    candidates: list[str] = []
    if folder:
        inside = folder.replace("\\", "/").rstrip("/") + "/" + name
        candidates.append(inside)
        candidates.extend(label + "/" + inside for label in labels)
    else:
        candidates.extend(label + "/" + name for label in labels)
        candidates.append(name)
    for candidate in candidates:
        if _placed(roots, candidate) is not None:
            return candidate
    return None


def plan_attachment_paths(
    roots: Any, user_text: str, names: Sequence[str],
) -> tuple[list[str], str | None]:
    """``(paths, None)``, or ``([], reason)`` when the owner must say more.

    With several attachments a path is used only when it is clear which
    attachment it belongs to: every one keeps its own name, or the owner wrote
    exactly one new name for each. Two attachments that would land on the same
    file are never saved.
    """
    if len(names) == 1:
        chosen = _pick_attachment_path(roots, user_text, names[0])
        return ([chosen], None) if chosen else ([], NEED_PATH)
    own = {_same_text(name) for name in names}
    files: list[str] = []
    folders: list[str] = []
    for value in _written_values(user_text, names):
        is_file = (_same_text(_base_name(value)) in own
                   or _ENDS_WITH_EXT.search(value) is not None)
        bucket = files if is_file else folders
        if _same_text(value) not in {_same_text(item) for item in bucket}:
            bucket.append(value)
    if len(folders) > 1:  # tier-limit-keep: 2 폴더를 둘 적으면 어느 파일이 어디인지 몰라 묻는다, 크기 상한 아님
        return [], NEED_PATH
    folder = folders[0] if folders else None
    given = {_same_text(_base_name(value)): value for value in files}
    if all(name in own for name in given):
        wanted = [given.get(_same_text(name), name) for name in names]
    elif len(files) == len(names) and not any(name in own for name in given):
        wanted = files
    else:
        return [], NEED_NAMES
    paths: list[str] = []
    placed: set[tuple[str, str]] = set()
    for value in wanted:
        chosen = value if _base_name(value) != value else None
        if chosen is None or _placed(roots, chosen) is None:
            chosen = _in_folder(roots, user_text, folder, value)
        target = _placed(roots, chosen) if chosen else None
        if chosen is None or target is None:
            return [], NEED_PATH
        key = (_same_text(target[0]), _same_text(target[1]))
        if key in placed:
            return [], NEED_NAMES
        placed.add(key)
        paths.append(chosen)
    return paths, None


def plan_question(reason: str) -> str:
    return (ATTACHMENT_SAVE_ANSWER_NEED_NAMES if reason == NEED_NAMES
            else ATTACHMENT_SAVE_ANSWER_NEED_PATH)


__all__ = [
    "ATTACHMENT_SAVE_ANSWER_NEED_NAMES",
    "ATTACHMENT_SAVE_ANSWER_NEED_PATH",
    "NEED_NAMES",
    "NEED_PATH",
    "plan_attachment_paths",
    "plan_question",
]
