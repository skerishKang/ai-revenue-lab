"""한 차례에서 문서를 어디까지 읽었는가.

긴 문서는 앞뒤 일부만 먼저 보이고 나머지는 구간으로 이어 읽는다. 어디까지 읽었는지는 모델의 말이
아니라 PC가 돌려준 구간으로 센다. 남은 곳이 있으면 모델에게 알리고, 그래도 남으면 답에 적는다.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import json
from typing import Any

from app.pc_file_chunk import pc_chunk_bytes

_WHOLE, _RANGE, _STORED = "claw.pc.read_file", "claw.pc.read_file_chunk", "claw.pc.read_output"
_FOUND = "claw.pc.search_output"  # 보관된 글 전체에서 찾는다
_UNITS = {"bytes": "바이트", "chars": "자"}
SHORTENED_NOTE = "문서가 길어, 앞에서 읽은 내용 일부가 이 답에 빠졌을 수 있습니다."


@dataclass(slots=True)
class _Document:
    path: str
    unit: str
    size: int
    end: int | None  # 이 단위로 센 문서의 끝. 끝까지 읽기 전에는 모를 수 있다.
    chosen: bool = True  # 읽은 곳이 모두 길이를 정해 고른 구간이다
    ranges: list[tuple[int, int]] = field(default_factory=list)

    def read_to(self) -> int:
        """처음부터 빈 곳 없이 읽은 끝."""
        at = 0
        for start, stop in sorted(self.ranges):
            if start > at:
                break
            at = max(at, stop)
        return at

    def unread(self) -> bool:
        return self.end is None or self.read_to() < self.end


def _number(value: Any) -> bool:
    return type(value) is int and value >= 0


def _path(arguments: Any) -> str:
    path = arguments.get("path") if isinstance(arguments, Mapping) else None
    return path.strip().replace("\\", "/").casefold() if isinstance(path, str) else ""


def _picked(arguments: Any) -> bool:
    """읽을 길이를 한 구간보다 짧게 정했는가. 문서를 이어 읽을 때는 정하지 않는다."""
    length = arguments.get("length") if isinstance(arguments, Mapping) else None
    return type(length) is int and length < pc_chunk_bytes()


def _range_of(output: Mapping[str, Any]) -> Mapping[str, Any] | None:
    try:
        page = json.loads(output["output"])
    except (KeyError, TypeError, ValueError):
        return None
    if (not isinstance(page, dict) or page.get("unit") not in _UNITS
            or not all(_number(page.get(name)) for name in ("size_bytes", "offset", "next_offset"))):
        return None  # 쪽, 줄, 칸으로 고른 읽기는 회원이 정한 만큼이다
    return page


def _documents(observations: Sequence[Any], asked: Mapping[int, Any]) -> list[_Document]:
    """읽은 차례대로. 같은 문서를 통째로도, 구간으로도 읽었으면 하나로 센다."""
    found: list[_Document] = []
    handles: dict[str, _Document] = {}

    def document(path: str, unit: str, size: int, end: int | None) -> _Document:
        one = next((seen for seen in reversed(found) if (seen.unit, seen.size) == (unit, size)
                    and (seen.path == path or not seen.path or not path)), None)
        if one is None:
            one = _Document(path, unit, size, end)
        else:
            found.remove(one)
            one.path = one.path or path
        found.append(one)  # 마지막에 읽은 문서가 맨 뒤다
        one.end = end if end is not None else one.end
        return one

    rows = [row for row in observations if isinstance(row, Mapping) and isinstance(row.get("tool_id"), str)]
    for at, row in enumerate(rows):
        output, tool, arguments = row.get("output"), row["tool_id"], asked.get(at)
        if not isinstance(output, Mapping) or output.get("execution_confirmed") is False:
            continue
        if tool in (_WHOLE, _RANGE) and (page := _range_of(output)) is not None:
            end = page["size_bytes"] if page["unit"] == "bytes" else page.get("text_chars")
            if page.get("eof") is True:
                end = page["next_offset"]
            one = document(_path(arguments), page["unit"], page["size_bytes"], end if _number(end) else None)
            one.ranges.append((page["offset"], page["next_offset"]))
            one.chosen = one.chosen and _picked(arguments)
        elif tool == _WHOLE:
            ref = output.get("output_ref")
            if (isinstance(ref, Mapping) and ref.get("truncated") is True and _number(ref.get("size"))
                    and output.get("content_is_image") is not True and "_pc_image" not in output):
                handles[str(ref.get("handle"))] = document(_path(arguments), "bytes", ref["size"], ref["size"])
        elif tool in (_STORED, _FOUND) and output.get("handle") in handles:
            one = handles[output["handle"]]
            if tool == _FOUND:
                one.ranges.append((0, one.size))
            elif _number(output.get("offset")) and _number(output.get("next_offset")):
                one.ranges.append((output["offset"], output["next_offset"]))
                one.chosen = one.chosen and _picked(arguments)
    return found


def _same_file(looked: _Document, read: _Document) -> bool:
    """통째로 보인 문서를 구간으로 다시 읽었는가. 길을 줄여 적거나 글자표가 달라도 같은 문서다."""
    if not looked.path or not read.path:
        return True  # 어느 파일인지 모르면 덜 읽었다고 하지 않는다
    return looked.size == read.size or looked.path.rsplit("/", 1)[-1] == read.path.rsplit("/", 1)[-1]


def unread(observations: Sequence[Any], asked: Mapping[int, Any] | None = None) -> dict[str, Any] | None:
    """마지막에 읽은, 끝까지 읽지 않은 문서. 모두 끝까지 읽었으면 None이다.

    ``asked``는 몇째 도구를 어떤 값으로 불렀는지다. ``chosen``이면 읽을 곳을 정해 준 읽기다.
    """
    documents = _documents(observations, asked or {})
    for one in reversed(documents):
        if not one.ranges and any(other.ranges and _same_file(one, other) for other in documents):
            continue
        if one.unread():
            return {"unit": one.unit, "size_bytes": one.size, "read_to": one.read_to(),
                    "read": sum(stop - start for start, stop in one.ranges), "chosen": bool(one.ranges) and one.chosen}
    return None


def unfinished_observation(left: Mapping[str, Any]) -> dict[str, Any]:
    """끝내려는 모델에게 주는 사실. 회원이 일부만 물었으면 그대로 끝낼 수 있다."""
    return {
        "event": "pc_document_unfinished", "unit": left["unit"], "size_bytes": left["size_bytes"],
        "read_to": left["read_to"], "tool_dispatched": False,
        "note": ("The document has not been read to its end. If the user asked about the whole document, continue "
                 "with claw.pc.read_file_chunk on the same path from offset read_to. If the user asked only about "
                 "the part already read, complete now."),
    }


def coverage_note(observations: Sequence[Any], asked: Mapping[int, Any] | None = None) -> str:
    left = unread(observations, asked)
    if left is None:
        return ""
    unit = _UNITS[left["unit"]]
    whole = f"{left['size_bytes']:,}바이트 문서"
    if not left["read"]:
        return f"{whole}의 앞부분과 끝부분만 읽었습니다."
    if not left["read_to"]:
        return f"{whole}에서 {left['read']:,}{unit}만 읽었습니다."
    return f"{whole}를 {left['read_to']:,}{unit}까지 읽었습니다. 나머지는 읽지 않았습니다."


__all__ = ["SHORTENED_NOTE", "coverage_note", "unfinished_observation", "unread"]
