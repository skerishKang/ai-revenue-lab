"""#9124 files level 6 - whether one file holds the text a search is for.

Used by the two paged searches (helper_file_walk). A text file is read piece by piece and never kept; a
PDF, Excel, Word or HWPX file is asked of the installed parser (helper_document_parser). A file that
could not be looked into is counted and, when its own name holds the text, still shown.

* A cloud file whose bytes are not on this PC is not opened: opening it would download it.
* A file this user may not read is one more file that could not be looked into.
"""
from __future__ import annotations

import codecs
import io
import os
from typing import Any, Callable, Iterator, Mapping, NamedTuple

from .helper_document_parser import MEDIA, ParserMissing, search_document
from .helper_file_more import place

#: The text files the server's own search looks into.
TEXT_EXTENSIONS = frozenset((
    ".txt .md .csv .log .json .xml .yml .yaml .html .css .js .ts .py .ps1 .sql .ini .cfg .bat .sh").split())
#: How much stands around a found text in the server command's answer: in all, and before it.
_SHOWN, _BEFORE = 200, 40
_MARKS = ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"),
          (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16"))


class Found(NamedTuple):
    """What looking into one file gave."""

    state: str  # "matched", "none" or "deferred"
    line: int | None = None
    snippet: str = ""
    reason: str = ""


NOTHING = Found("none")


def _pieces(path: str) -> Iterator[str]:
    with open(path, "rb") as raw:
        head = raw.read(len(codecs.BOM_UTF32_LE))
        raw.seek(0)
        encoding = next((name for mark, name in _MARKS if head.startswith(mark)), "utf-8")
        with io.TextIOWrapper(raw, encoding=encoding, errors="replace", newline="") as text:
            while piece := text.read(io.DEFAULT_BUFFER_SIZE):
                yield piece


def _text(path: str, query: str, tick: Callable[[], None], *, whole_line: bool) -> Found:
    """The first place in one text file, with its line and a little of what stands around it."""
    tail, line = "", 1
    for piece in _pieces(path):
        tick()
        text = tail + piece
        index = place(text, query)
        if index >= 0:
            start = max(0, index - _BEFORE)
            end = len(text)
            if whole_line:
                start = max(text.rfind("\n", 0, index) + 1, start)
                end = next((at for at in [text.find("\n", index)] if at >= 0), end)
            shown = text[start:min(end, start + _SHOWN)]
            return Found("matched", line + text.count("\n", 0, index), shown.strip())
        kept = min(len(query) + (-1 if whole_line else 2), len(text))
        cut = len(text) - kept
        line += text.count("\n", 0, cut)
        tail = text[cut:]
    return NOTHING


def is_document(name: str) -> bool:
    return os.path.splitext(name)[1].lower() in MEDIA


def looks_inside(name: str) -> bool:
    return is_document(name) or os.path.splitext(name)[1].lower() in TEXT_EXTENSIONS


def look_into(path: str, size: int, op: Mapping[str, Any], tick: Callable[[], None], *,
              whole_line: bool, bounded_text: bool) -> Found:
    """What one file holds. ``whole_line`` and ``bounded_text`` are where the two server commands differ."""
    name, bound = os.path.basename(path), op["content_max_bytes"]
    document = is_document(name)
    if bound is not None and size > bound and (document or bounded_text):
        return Found("deferred", reason="source_limit_exceeded")
    try:
        if not document:
            return _text(path, op["query"], tick, whole_line=whole_line)
        with open(path, "rb") as source:
            answer = search_document(source, name=name, size=size, query=op["query"], tick=tick)
    except ParserMissing:
        return Found("deferred", reason="extractor_unavailable")
    except OSError:
        return Found("deferred", reason="read_failed")
    if "error" in answer:
        return Found("deferred", reason=answer["error"])
    return NOTHING if answer["snippet"] is None else Found("matched", snippet=answer["snippet"])


__all__ = ["Found", "NOTHING", "TEXT_EXTENSIONS", "is_document", "look_into", "looks_inside"]
