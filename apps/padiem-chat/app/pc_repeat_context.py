"""Lossless directory-list references in the PC step transcript only."""

from __future__ import annotations

import re
from typing import NamedTuple


_SAME = "아래 목록과 같음"
_LOCATION = re.compile(r"파일|폴더|디렉터리|드라이브|루트")
_LIST_LABEL = re.compile(r"목록|항목|파일이|내용물|폴더:|디렉터리:")
_ENGLISH = re.compile(r"\b(?:files|folders|directory listing|folder contents|file list|entries in)\b", re.I)
_QUOTED = re.compile(r"```|~~~|본문|파일\s*내용|file contents?|^(?:user|assistant|system):", re.I | re.M)
_ACTION = re.compile(
    r"실패|취소|저장|삭제|덮어쓰|확인|이어\s*읽|오프셋|다음\s*위치|"
    r"\b(?:failed|error|cancelled|canceled|save|saved|delete|confirm|offset|resume|continue reading|next byte)\b", re.I,
)
_STATUS_END = re.compile(
    r"(?:습니다|입니다|합니다|됩니다)[.!](?:\s+(?:다음\s*위치|오프셋):\s*\d[\d,]*\s*바이트\.)?$|"
    r"(?:할까요|을까요|릴까요|습니까|인가요)\?$"
)
_BULLET = re.compile(r"(?:[-*•+] |\d+[.)] )(.+)")
_NAME = re.compile(r'[^<>:"/\\|?*\r\n]+(?:\.\w+|[/\\])')
_FILE_PROSE = re.compile(
    r"^(?:(?:please|currently|now|successfully|already|just|I|we)\s+)*"
    r"(?:(?:select|pick|open|read|load|process|fail|start|finish)(?:ed|ing)?|"
    r"choose|choosing|chose|chosen|selection|failure|(?:sav|delet|mov|renam)(?:e|ed|ing))\s+|"
    r"^(?:파일(?:을|이)?\s+)?(?:(?:선택|선정|지정|고르|고른|골라|골랐|뽑|열기|열었|열어|열린|"
    r"읽|불러|처리|진행|완료|시도)\S*|연|열)\s+|"
    r"\b(?:(?:could\s+not|couldn't|can\s*not|can't|unable\s+to)\s+(?:open|read|find|access|load|process)|"
    r"(?:permission|access)\s+denied|not\s+found|no\s+such\s+file|"
    r"read(?:ing)?\s+(?:(?:from|at)\s+bytes?|\d+\s+bytes?\s+from))\b|"
    r"오류|에러|(?:권한|접근)\s*(?:없|거부)|(?:열|읽을|찾을|접근할)\s*수\s*없|"
    r"(?:열|읽|찾|접근하)지\s*못|(?:열기|읽기|접근)\s*불가|(?:이어서|계속)\s*읽|"
    r"읽기\s*시작|(?:(?<!\d)\d+\s*바이트|바이트\s*\d+)\s*(?:부터|에서|이후)", re.I,
)
_NAME_COLUMNS = {"이름", "파일명", "파일 이름", "name", "file name", "filename"}
_TYPES = {"종류", "유형", "형식", "type", "kind"}
_DETAILS = _TYPES | {"크기", "size", "#", "번호"}
_FOLDER = {"folder", "directory", "폴더", "디렉터리"}
_SIZE = re.compile(r"-|[\d,.]+(?:\s*(?:[kmgt]?i?b|bytes?|바이트))?", re.I)


class _Listing(NamedTuple):
    heading: str
    rows: str
    tail: str


def _heading(line: str) -> bool:
    return bool(_ENGLISH.search(line) or (_LOCATION.search(line) and _LIST_LABEL.search(line)))


def _file_name(value: str, *, folder: bool = False) -> bool:
    value = value.strip()
    quoted = re.fullmatch(r"`([^`]+)`", value)
    if quoted:
        value = quoted[1]
    elif "`" in value or _ACTION.search(value) or _FILE_PROSE.search(value):
        return False
    return bool(_NAME.fullmatch(value) or (folder and value.strip()))


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _file_record(record: dict[str, str]) -> bool:
    for column, value in record.items():
        if column in {"크기", "size"} and not _SIZE.fullmatch(value):
            return False
        if column in {"#", "번호"} and not value.isdecimal():
            return False
        if column in _TYPES and (_ACTION.search(value) or not re.fullmatch(r"[\w.-]+", value)):
            return False
    folder = any(record[k].casefold() in _FOLDER for k in _TYPES.intersection(record))
    return all(_file_name(record[k], folder=folder) for k in _NAME_COLUMNS.intersection(record))


def _file_table(rows: list[str]) -> bool:
    columns = _cells(rows[0].casefold())
    names = _NAME_COLUMNS.intersection(columns)
    if not names or set(columns) - _NAME_COLUMNS - _DETAILS:
        return False
    if len(set(columns)) != len(columns) or not rows[2:]:
        return False
    separator = _cells(rows[1])
    if len(separator) != len(columns) or not all(re.fullmatch(r":?-+:?", cell) for cell in separator):
        return False
    for row in rows[2:]:
        cells = _cells(row)
        if "|" not in row or len(cells) != len(columns):
            return False
        if not _file_record(dict(zip(columns, cells, strict=True))):
            return False
    return True


def _file_rows(block: str) -> bool:
    rows = block.splitlines()
    if "|" in rows[0]:
        return _file_table(rows)
    for row in rows:
        bullet = _BULLET.fullmatch(row.strip())
        if not bullet or not _file_name(bullet[1]):
            return False
    return True


def _status(line: str) -> bool:
    if _heading(line) or _BULLET.match(line.strip()) or "|" in line or _file_name(line):
        return False
    return bool(_ACTION.search(line) and _STATUS_END.search(line.rstrip()))


def _listing(text: str) -> _Listing | None:
    """Reject mixed blocks rather than matching only a common prefix of two lists."""
    if _QUOTED.search(text) or _SAME in text:
        return None
    start = 0
    inline = False
    for raw in text.splitlines(keepends=True):
        line = raw.rstrip("\r\n")
        if line.startswith("|") and _NAME_COLUMNS.intersection(_cells(line.casefold())):
            break
        if _heading(line):
            title, separator, names = line.rpartition(": ")
            inline = bool(separator and _heading(title) and ", " in names)
            start += len(title + separator) if inline else len(raw)
            break
        if "|" in line or _BULLET.match(line.strip()):
            return None
        start += len(raw)
    else:
        return None
    # Keep the exact heading, line endings and any separate status paragraph.
    rest = text[start:].lstrip("\r\n")
    boundary = re.search(r"\r?\n\r?\n", rest)
    block = rest[:boundary.start()] if boundary else rest
    tail = rest[len(block):]
    if not block:
        return None
    if not all(_status(line) for line in tail.splitlines() if line.strip()):
        return None
    if inline:
        if not all(_file_name(name) for name in block.split(", ")):
            return None
    elif not _file_rows(block):
        return None
    return _Listing(text[:len(text) - len(rest)], block, tail)


def fold_repeated_lists(history: tuple[dict[str, str], ...]) -> list[dict[str, str]]:
    """Look forward within the already bounded history, without editing any turn."""
    rendered = list(history)
    following = None
    for index in reversed(range(len(history))):
        item = history[index]
        if item["role"] != "assistant":
            continue
        text = item["content"]
        if "\n" not in text and _status(text):
            continue
        listing = _listing(text)
        if listing and following and listing.heading == following.heading and listing.rows == following.rows:
            if len(listing.rows.encode()) > len(_SAME.encode()):
                rendered[index] = {**item, "content": listing.heading + _SAME + listing.tail}
        following = listing
    return rendered
