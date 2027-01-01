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
NEED_FOLDER = "need_folder"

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
_PARTICLE = r"(?:에다가|에다|에|으로|로)"
_TRAILING_PARTICLE = re.compile(r"(?P<stem>.+?)" + _PARTICLE + r"\Z")
_SPACED_WORD = re.compile(r"\s+([^\s\"'<>|,]+)(?=\s)")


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


def _root_path_text(roots: Any) -> list[str]:
    result: list[str] = []
    for root in (roots or ()):
        if not isinstance(root, Mapping):
            continue
        raw = root.get("path")
        if isinstance(raw, str) and raw:
            result.append(raw.replace("\\", "/").rstrip("/").casefold())
    return result


def _is_root_path(value: str, roots: Any) -> bool:
    text = value.replace("\\", "/").rstrip("/").casefold()
    return text in _root_path_text(roots)


def _particle_stem(value: str, user_text: str, end: int) -> str | None:
    """The path before a closed particle, only when a space follows it."""
    if end >= len(user_text) or not user_text[end].isspace():
        return None
    found = _TRAILING_PARTICLE.search(value)
    return None if found is None else found.group("stem")


def _next_word_has_particle(user_text: str, end: int) -> bool:
    """The folder name was split by a space before its particle."""
    match = _SPACED_WORD.match(user_text, end)
    if match is None:
        return False
    word = match.group(1)
    return _ENDS_WITH_EXT.search(word) is None and _TRAILING_PARTICLE.search(word) is not None


def _next_word_is_folder_particle(user_text: str, end: int) -> bool:
    """The path ends before the plain word for a folder and its particle."""
    match = _SPACED_WORD.match(user_text, end)
    if match is None:
        return False
    word = match.group(1)
    if _ENDS_WITH_EXT.search(word) is not None:
        return False
    found = _TRAILING_PARTICLE.search(word)
    return found is not None and found.group("stem") == "폴더"


def _placed(roots: Any, candidate: str) -> tuple[str, str] | None:
    picked = pick_attachment_root(roots, candidate)
    if picked is None:
        return None
    root, relative = picked
    if not relative or relative in (".", ""):
        return None
    return str(root), str(relative)


def _single_attachment_path(
    roots: Any, user_text: str, default_name: str,
) -> tuple[str | None, bool, str | None]:
    """``(path, ask_anyway, reason)`` for one attachment.

    ``ask_anyway`` is set when a particle was cut away from a folder deeper
    than an approved root: that folder may really end in the cut syllable, so
    the destination is shown and confirmed before anything is written.
    """
    quoted = [(m.start(), m.end(), m.group(1).strip())
              for m in _PATH_QUOTED.finditer(user_text)]
    quoted_spans = [(start, end) for start, end, _ in quoted]
    windows = [(m.start(), m.end(), m.group(1).strip())
               for m in _PATH_WINDOWS.finditer(user_text)
               if not _overlaps(m.start(), quoted_spans)]
    spans = [*quoted_spans, *((start, end) for start, end, _ in windows)]

    name_written, *other_names = _written_new_names(user_text, spans) or [""]
    for _start, _end, value in quoted:
        # Quoted paths are verbatim: a file keeps its name, a folder holds one.
        if _ENDS_WITH_EXT.search(value):
            if _placed(roots, value) is not None:
                return value, False, None
            return None, False, NEED_PATH
        if other_names:
            return None, False, NEED_PATH
        chosen = _join_folder(value, name_written or default_name)
        return (chosen, False, None) if _placed(roots, chosen) is not None else (None, False, NEED_PATH)
    for _start, end, value in windows:
        if value.rstrip("\\/") != value:
            # A trailing separator names a folder, never a file.
            if other_names:
                return None, False, NEED_PATH
            chosen = _join_folder(value, name_written or default_name)
            if _placed(roots, chosen) is None:
                return None, False, NEED_PATH
            return chosen, not _is_root_path(value, roots), None
        stem = _particle_stem(value, user_text, end)
        if stem is None and _TRAILING_PARTICLE.search(value) is not None:
            return None, False, NEED_PATH  # A particle at the very end has no clear boundary.
        if stem is not None:
            if _ENDS_WITH_EXT.search(stem):
                return (stem, False, None) if _placed(roots, stem) is not None else (None, False, NEED_PATH)
            if other_names:
                return None, False, NEED_PATH
            chosen = _join_folder(stem, name_written or default_name)
            if _placed(roots, chosen) is None:
                return None, False, NEED_PATH
            return chosen, not _is_root_path(stem, roots), None
        if _next_word_is_folder_particle(user_text, end):
            if other_names:
                return None, False, NEED_PATH
            chosen = _join_folder(value, name_written or default_name)
            if _placed(roots, chosen) is None:
                return None, False, NEED_PATH
            return chosen, not _is_root_path(value, roots), None
        if _next_word_has_particle(user_text, end):
            # A space split the folder name from its particle; do not guess.
            return None, False, NEED_PATH
        if _HANGUL_TAIL.search(value):
            # An unquoted Korean folder name with no recognized particle is
            # ambiguous only when a new name was written beside it.
            if name_written:
                return None, False, NEED_PATH
        if _placed(roots, value) is not None:
            return value, False, None
        return None, False, NEED_PATH
    labels = [label for label in _root_labels(roots) if label in user_text]
    if name_written and labels:
        if not other_names and len(labels) == 1:
            chosen = _join_folder(labels[0], name_written)
            if _placed(roots, chosen) is not None:
                return chosen, False, None
        return None, False, NEED_PATH
    for label in labels:
        chosen = label + "/" + default_name
        if _placed(roots, chosen) is not None:
            return chosen, False, None
    return None, False, NEED_FOLDER


def _pick_attachment_path(roots: Any, user_text: str, default_name: str) -> str | None:
    chosen, _ask_anyway, _reason = _single_attachment_path(roots, user_text, default_name)
    return chosen


def single_attachment_needs_confirmation(
    roots: Any, user_text: str, names: Sequence[str],
) -> bool:
    """True when this one save must be shown and confirmed even without a grant."""
    if len(names) != 1:
        return False
    _chosen, ask_anyway, _reason = _single_attachment_path(roots, user_text, names[0])
    return ask_anyway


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
        chosen, _ask_anyway, reason = _single_attachment_path(roots, user_text, names[0])
        return ([chosen], None) if chosen else ([], reason or NEED_PATH)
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
    if (folder is None
            and not any(label in user_text for label in _root_labels(roots))
            and all(_base_name(value) == value for value in wanted)):
        return [], NEED_FOLDER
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


def plan_question(reason: str, roots: Any = None) -> str:
    if reason == NEED_NAMES:
        return ATTACHMENT_SAVE_ANSWER_NEED_NAMES
    if reason == NEED_FOLDER:
        labels = _root_labels(roots)
        if labels:
            return ("PC의 어느 폴더에 저장할까요? 등록된 폴더: " + ", ".join(labels)
                    + ". 폴더 이름을 적어 다시 보내 주세요.")
    return ATTACHMENT_SAVE_ANSWER_NEED_PATH


__all__ = [
    "ATTACHMENT_SAVE_ANSWER_NEED_NAMES",
    "ATTACHMENT_SAVE_ANSWER_NEED_PATH",
    "NEED_FOLDER",
    "NEED_NAMES",
    "NEED_PATH",
    "plan_attachment_paths",
    "plan_question",
]
