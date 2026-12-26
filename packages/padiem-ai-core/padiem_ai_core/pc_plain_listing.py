"""The answer to a question that only asked for the names, written from the PC's own result.

Nobody retypes the names: they are shown letter for letter, in the order the result has them, folders
before files. Anything this cannot say truthfully returns None and the model answers as before: a
result that is not a clean success, a part of one, a name that would not be shown as it is.

The PC runs these commands without an exit code to report, so a clean success is either a reported 0 or
output that proves itself: a folder page the PC counted (its own offset, total and more), a search the PC
says it completed, drives with every column that was asked for.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
from typing import Any

from .pc_command_ending import ended_cleanly, ended_unseen

LANGUAGES = ("ko", "en")
_COPY = {
    "ko": {
        "all": "모두 {n}개", "page": "모두 {total}개 가운데 {first}~{last}번째", "page_open": "{first}~{last}번째",
        "split": " (폴더 {folders}개, 파일 {files}개)", "folders": "폴더", "files": "파일", "empty": "비어 있어요.",
        "more": "더 있어요. “이어서 보여 줘”라고 하면 다음 이름을 보여 드릴게요.",
        "found": "이름에 {query}(이)가 든 파일 {n}개", "none": "이름에 {query}(이)가 든 파일이 없어요.", "drives": "드라이브 {n}개",
        "no_drives": "보이는 드라이브가 없어요.",
    },
    "en": {
        "all": "{n} in total", "page": "{first}–{last} of {total}", "page_open": "{first}–{last}",
        "split": " (folders: {folders}, files: {files})", "folders": "Folders", "files": "Files",
        "empty": "This folder is empty.", "more": "There is more. Say “show more” to see the next names.",
        "found": "Files whose name contains {query}: {n}", "none": "No file name contains {query}.",
        "drives": "Drives: {n}", "no_drives": "No drive is visible.",
    },
}


def parse_plain_listing(value: Any) -> dict[str, str]:
    """Whose PC it is and in which language to say it. Text to show, never a target."""
    if (not isinstance(value, Mapping) or set(value) != {"pc", "language"} or value["language"] not in LANGUAGES
            or not _shown(value["pc"])):
        raise ValueError("invalid plain listing")
    return {"pc": value["pc"], "language": value["language"]}


def plain_listing_answer(tool_id: str, arguments: Mapping[str, Any], output: Any, plain: Mapping[str, str]) -> str | None:
    if not isinstance(output, Mapping) or output.get("execution_confirmed") is not True:
        return None
    ending = output.get("termination"), output.get("exit_code")
    unseen = ended_unseen(*ending)
    if not unseen and not ended_cleanly(*ending):
        return None
    copy = _COPY[plain["language"]]
    if tool_id == "claw.pc.query_drives":
        names = _drives(output, unseen)
        return None if names is None else _written(
            [plain["pc"]], copy["drives"].format(n=len(names)) if names else copy["no_drives"], [(None, names)])
    where = [plain["pc"], arguments.get("path")]
    if tool_id == "claw.pc.list_files":
        return None if unseen and output.get("page_unproven") else _folder(output, where, copy)
    if tool_id == "claw.pc.search_files":
        return _found(output, where, arguments.get("query"), copy, unseen)
    return None


def _folder(output: Mapping[str, Any], where: list, copy: Mapping[str, str]) -> str | None:
    items, offset, total = output.get("items"), output.get("offset"), output.get("total")
    more = output.get("has_more")
    if (output.get("ok") is not True or not isinstance(items, list) or type(offset) is not int or type(more) is not bool
            or output.get("truncated") is not False or output.get("skipped_folders") not in (None, 0)
            or output.get("entry_count") != len(items) or (more and not items)
            or not (total is None and more or type(total) is int
                    and (total > offset + len(items) if more else total == offset + len(items)))
            or any(not isinstance(item, Mapping) or item.get("type") not in ("dir", "file") for item in items)):
        return None
    folders = [item.get("name") for item in items if item["type"] == "dir"]
    files = [item.get("name") for item in items if item["type"] == "file"]
    if not items:
        return _written(where, copy["empty"], []) if offset == 0 else None
    whole = not more and offset == 0
    said = copy["all" if whole else "page" if total is not None else "page_open"].format(
        n=len(items), total=total, first=offset + 1, last=offset + len(items))
    return _written(where, said + copy["split"].format(folders=len(folders), files=len(files)),
                    [(copy["folders"], folders), (copy["files"], files)], copy["more"] if more else None)


def _found(output: Mapping[str, Any], where: list, query: Any, copy: Mapping[str, str], unseen: bool) -> str | None:
    try:
        found = json.loads(output["output"])
    except (KeyError, TypeError, ValueError):
        return None
    entries = found.get("entries") if isinstance(found, dict) else None
    if (not isinstance(entries, list) or found.get("ok") is not True or found.get("count") != len(entries)
            or any(found.get(name) is not False for name in ("has_more", "truncated", "scan_truncated"))
            or found.get("status", None if unseen else "completed") != "completed" or found.get("skipped_folders") not in (None, 0)
            or any(not isinstance(entry, dict) for entry in entries) or not _shown(query)):
        return None
    names = [entry.get("path") for entry in entries]
    return _written(where, (copy["found"], copy["none"])[not names], [(None, names)], query=query)


def _drives(output: Mapping[str, Any], unseen: bool) -> list[Any] | None:
    try:
        rows = json.loads(output["output"]) if output.get("output_ref") is None else None
    except (KeyError, TypeError, ValueError):
        return None
    rows = [rows] if isinstance(rows, dict) else rows
    if not isinstance(rows, list) or any(not isinstance(row, dict) or not _shown(row.get("Name")) for row in rows):
        return None
    if unseen and (not rows or any(set(row) != {"Name", "Root", "Used", "Free"} for row in rows)):
        return None
    return [row["Name"] + ":" for row in rows]


def _shown(name: Any) -> bool:
    """Whether the screen and the saved conversation keep this text exactly."""
    return isinstance(name, str) and bool(name.strip()) and name.isprintable()


def _written(where: list, said: str, groups: Sequence[tuple[str | None, list]], more: str | None = None,
             query: str | None = None) -> str | None:
    names = [name for _title, group in groups for name in group]
    if not all(_shown(text) for text in [*where, *names]):
        return None
    head, body = (any("`" in text for text in texts) for texts in ([*where, query or ""], names))
    mark = (lambda text: text) if head else (lambda text: "`" + text + "`")
    first = said if query is None else said.format(query=mark(query), n=len(names))
    first = " · ".join(mark(text) for text in where) + " — " + first
    lines = []
    for title, group in groups:
        if group:
            lines += ["", *([title if head or body else f"**{title}**"] if title else []),
                      *("- " + (name if head or body else "`" + name + "`") for name in group)]
    # A name with this very mark in it can only be shown as it is inside a block of its own.
    if head:
        lines = ["```", first, *lines, "```"]
    elif body:
        lines = [first, "", "```", *lines[1:], "```"]
    else:
        lines = [first, *lines]
    return "\n".join(lines + (["", more] if more else []))


__all__ = ["LANGUAGES", "parse_plain_listing", "plain_listing_answer"]
