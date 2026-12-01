"""One already authorized PC document, searched through a seekable file.

This reviewed child is bundled into the signed PC search command. It opens the
candidate read-only and emits only a match snippet or a closed refusal. ZIP
members are parsed in blocks without extraction or external entities; PDFs
use the existing Core reader one page at a time.
"""
from __future__ import annotations

import base64
import json
import re
import stat
import sys
from pathlib import Path
from xml.parsers import expat
from zipfile import ZipFile


class MatchFound(Exception):
    pass


class Refused(Exception):
    pass


class Matcher:
    def __init__(self, query: str, cancelled: Path):
        self.needle = re.compile(re.escape(query), re.IGNORECASE)
        self.keep = len(query) - 1
        self.cancelled = cancelled
        self.tail = ""

    def check_cancelled(self):
        if self.cancelled.exists():
            raise Refused("cancelled")

    def reset(self):
        self.tail = ""

    def feed(self, part: str):
        text = self.tail + part
        hit = self.needle.search(text)
        if hit is not None:
            raise MatchFound(text[max(0, hit.start() - 40):][:200].strip())
        self.tail = text[-self.keep:] if self.keep else ""


def _reject_dtd(*_args):
    raise Refused("invalid_document")


def _check_archive(archive: ZipFile, source):
    from padiem_ai_core.document_normalization import (
        MAX_OOXML_TOTAL_INFLATION_RATIO, _is_link_member, _safe_ooxml_member,
    )

    length = source.seek(0, 2)
    total = 0
    for member in archive.infolist():
        if not _safe_ooxml_member(member.filename) or _is_link_member(member):
            raise Refused("invalid_document")
        source.seek(member.header_offset)
        header = source.read(8)
        if member.flag_bits & 1 or (header[:4] == b"PK\x03\x04" and header[6] & 1):
            raise Refused("encrypted")
        total += member.file_size
    if total > length * MAX_OOXML_TOTAL_INFLATION_RATIO:
        raise Refused("invalid_document")


def _match_xml(
    stream, matcher: Matcher, *, units: set[str], text: set[str],
    shared_indexes: set[int] | None = None, shared_table: bool = False,
):
    parser = expat.ParserCreate(namespace_separator="}")
    parser.StartDoctypeDeclHandler = _reject_dtd
    parser.ExternalEntityRefHandler = _reject_dtd
    active: list[bool] = []
    shared_cells: list[bool] = []
    reference: str | None = None
    shared_row = -1

    def start(qualified, attributes):
        nonlocal reference, shared_row
        name = qualified.rsplit("}", 1)[-1]
        if name in units:
            matcher.reset()
        if name == "si":
            shared_row += 1
        if name == "v" and shared_indexes is not None and any(shared_cells):
            reference = ""
        active.append(name in text and reference is None
                      and (not shared_table or shared_row in shared_indexes))
        shared_cells.append(name == "c" and attributes.get("t") == "s")
        if name == "f" and active[-1]:
            matcher.feed("=")

    def end(qualified):
        nonlocal reference
        name = qualified.rsplit("}", 1)[-1]
        if name in units:
            matcher.reset()
        if name == "v" and reference is not None:
            # The shared-string index is OOXML unsignedInt storage metadata.
            if reference.isascii() and reference.isdecimal() and int(reference) < 2**32:
                shared_indexes.add(int(reference))
            reference = None
        active.pop()
        shared_cells.pop()

    def characters(value):
        nonlocal reference
        if reference is not None:
            reference = reference + value if len(reference) + len(value) <= 10 else "invalid"
        elif active and active[-1]:
            matcher.feed(value)

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = characters
    # tier-limit-keep: 4 parser streaming buffer; not a total file or document quota.
    while block := stream.read(65_536):
        matcher.check_cancelled()
        parser.Parse(block, False)
    parser.Parse(b"", True)


def _xlsx_search(archive: ZipFile, matcher: Matcher):
    shared_indexes: set[int] = set()
    worksheets = [member for member in archive.infolist()
                  if re.fullmatch(r"xl/worksheets/[^/]+\.xml", member.filename)]
    if not worksheets:
        raise Refused("invalid_document")
    for sheet in worksheets:
        matcher.reset()
        with archive.open(sheet) as stream:
            _match_xml(stream, matcher, units={"c"}, text={"t", "f", "v"},
                       shared_indexes=shared_indexes)
    if shared_indexes:
        matcher.reset()
        with archive.open("xl/sharedStrings.xml") as stream:
            _match_xml(stream, matcher, units={"si"}, text={"t"},
                       shared_indexes=shared_indexes, shared_table=True)


def _zip_search(source, extension: str, matcher: Matcher):
    with ZipFile(source) as archive:
        _check_archive(archive, source)
        if extension == ".xlsx":
            _xlsx_search(archive, matcher)
            return
        members = {
            ".docx": re.compile(r"word/document\.xml"),
            ".hwpx": re.compile(r"Contents/section\d+\.xml", re.IGNORECASE),
        }[extension]
        scanned = False
        for member in archive.infolist():
            if members.fullmatch(member.filename):
                scanned = True
                matcher.reset()
                with archive.open(member) as stream:
                    _match_xml(stream, matcher, units={"p"}, text={"t"})
        if not scanned:
            raise Refused("invalid_document")


def _pdf_search(source, matcher: Matcher):
    from padiem_ai_core.document_normalization import DocumentNormalizationError, _open_pdf_reader

    try:
        reader = _open_pdf_reader(source, recover_broken_structure=True)
        for page in reader.pages:
            matcher.check_cancelled()
            matcher.reset()
            matcher.feed(page.extract_text() or "")
    except DocumentNormalizationError as exc:
        raise Refused({
            "pdf_encrypted": "encrypted",
            "document_dependency_unavailable": "extractor_unavailable",
        }.get(exc.code, "invalid_document")) from None


def search_document(path: Path, query: str, cancelled: Path) -> dict:
    try:
        for node in (path, *path.parents):
            attributes = node.lstat()
            if (stat.S_ISLNK(attributes.st_mode)
                    or getattr(attributes, "st_file_attributes", 0) & (1024 | 4096 | 4194304)):
                raise Refused("read_failed")
        matcher = Matcher(query, cancelled)
        matcher.check_cancelled()
        with path.open("rb") as source:
            extension = path.suffix.lower()
            if extension == ".pdf":
                _pdf_search(source, matcher)
            else:
                _zip_search(source, extension, matcher)
    except MatchFound as exc:
        return {"ok": True, "snippet": str(exc)}
    except Refused as exc:
        return {"ok": False, "reason": str(exc)}
    except (ImportError, ModuleNotFoundError):
        return {"ok": False, "reason": "extractor_unavailable"}
    except Exception:
        return {"ok": False, "reason": "invalid_document"}
    return {"ok": True, "snippet": None}


def main():
    try:
        request = json.loads(base64.b64decode(sys.stdin.buffer.readline(), validate=False))
        report = search_document(Path(request["path"]), request["query"], Path(request["cancel"]))
    except Exception:
        report = {"ok": False, "reason": "invalid_document"}
    print(json.dumps(report, ensure_ascii=True))


if __name__ == "__main__":
    main()
