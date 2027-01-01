"""Document export for quote and order drafts (#2016).

Generates Korean business format files (DOCX) from draft outcomes.
- DOCX: Standard-conforming ECMA-376 / ISO/IEC 29500 WordprocessingML zip package (stdlib only).
- HWPX: Documented decision; fails closed with explicit explanation.
- Legacy HWP: Explicit non-goal; fails closed.
- MD: Preserved default byte-identical behavior.

#2115 adds the web/mobile-safe in-memory artifact handoff built on exactly the
same deterministic renderer: ``build_document_artifact`` returns bounded bytes
plus product-safe metadata, with no filesystem write. Raw document bytes stay
private to the result object; ``public_projection()`` is the JSON-safe
descriptor for later UI/transport consumers. Storage, HTTP routes, R2/DB,
share links, and connector sending are out of scope for this boundary.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import io
import re
from pathlib import Path
from typing import Any, Mapping, Sequence
import xml.sax.saxutils as saxutils
import zipfile

from .p01_adapter import P01AdapterError


SUPPORTED_DOCUMENT_FORMATS = ("md", "docx", "hwpx")
HWPX_EXPORT_DECISION = "DOCUMENTED_DECISION"
LEGACY_HWP_EXPORT_DECISION = "UNSUPPORTED_BINARY_HWP_NON_GOAL"

DOCUMENT_ARTIFACT_KIND = "claw.generated_document"
DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MD_MEDIA_TYPE = "text/markdown"
DOCUMENT_ARTIFACT_MEDIA_TYPES = {"docx": DOCX_MEDIA_TYPE, "md": MD_MEDIA_TYPE}
# Conservative bound for in-memory handoff artifacts: deterministic business
# documents are a few KB; this only stops pathological inputs from pinning RAM.
MAX_DOCUMENT_ARTIFACT_BYTES = 8 * 1024 * 1024
DOCUMENT_FILENAME_MAX_CHARS = 120
DOCUMENT_DISPLAY_TEXT_MAX_CHARS = 120
_SAFE_FILENAME_FALLBACK_BASE = "document"
_SAFE_FILENAME_KEEP_RE = re.compile(
    r"[^0-9A-Za-z\u1100-\u11FF\u3130-\u318F\uAC00-\uD7A3._\-]"
)
_SAFE_FILENAME_COLLAPSE_RE = re.compile(r"[-_.]{2,}")


class DocumentExportError(P01AdapterError):
    """Fail-closed document export error."""


def escape_xml(text: str) -> str:
    """Escapes XML entities safely for OOXML."""
    return saxutils.escape(text, entities={'"': "&quot;", "'": "&apos;"})


def _normalize_export_format(file_format: str) -> str:
    """Fail-closed format gate shared by file export and artifact handoff.

    Returns the normalized exportable format ("md" or "docx"); unsupported
    HWP/HWPX and unknown formats raise exactly the historical error codes and
    messages preserved from #2016.
    """
    normalized_format = file_format.strip().lower()

    if normalized_format == "hwp":
        raise DocumentExportError(
            "document_format_unsupported",
            "legacy HWP binary format is unsupported (non-goal); use docx or md instead",
        )

    if normalized_format == "hwpx":
        raise DocumentExportError(
            "document_format_unsupported",
            "HWPX export is deferred per documented architecture decision; use docx or md instead",
        )

    if normalized_format not in ("md", "docx"):
        raise DocumentExportError(
            "document_format_unsupported",
            f"unsupported document format: {file_format} (allowed: md, docx, hwpx)",
        )
    return normalized_format


def _outcome_docx_bytes(
    *,
    title: str,
    metadata_fields: Sequence[tuple[str, str]],
    section_title: str,
    body_text: str,
    items: Sequence[Sequence[str]],
    total: str,
) -> bytes:
    """The single deterministic DOCX composition for quote/order outcomes."""
    table_headers = ("품명", "수량", "단가", "금액")
    table_rows = list(items)
    table_rows.append(("합계", "", "", total))
    return generate_docx_bytes(
        title=title,
        metadata_fields=metadata_fields,
        section_title=section_title,
        body_text=body_text,
        table_headers=table_headers,
        table_rows=table_rows,
        footer_text="Padiem Claw · Deterministic Flow Calculation Verified",
    )


def safe_document_filename(display_title: str, file_format: str) -> str:
    """Product-safe filename: bounded, path-free, extension-controlled.

    Whitespace and unsafe characters collapse; path separators, traversal,
    control characters, drive letters, and caller-supplied trailing
    extensions cannot survive. Korean (Hangul) titles are preserved.
    """
    normalized_format = _normalize_export_format(file_format)
    base = display_title if isinstance(display_title, str) else ""
    # Strip anything path-like the sanitizer might otherwise keep.
    for separator in ("\\", "/"):
        base = base.replace(separator, " ")
    base = base.replace(":", " ")
    base = _SAFE_FILENAME_KEEP_RE.sub("-", base)
    base = _SAFE_FILENAME_COLLAPSE_RE.sub("-", base).strip("-")
    base = base.strip(".")
    if len(base) > DOCUMENT_FILENAME_MAX_CHARS:
        base = base[:DOCUMENT_FILENAME_MAX_CHARS].rstrip("-.")
    if not base:
        base = _SAFE_FILENAME_FALLBACK_BASE
    return f"{base}.{normalized_format}"


def _build_content_types_xml(*, rich: bool = False) -> str:
    extra = ""
    if rich:
        extra = (
            '  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>\n'
            '  <Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>\n'
        )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        '  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
        '  <Default Extension="xml" ContentType="application/xml"/>\n'
        '  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>\n'
        f'{extra}'
        '</Types>'
    )


def _build_root_rels_xml() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>\n'
        '</Relationships>'
    )


def _build_document_rels_xml() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>\n'
        '  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering" Target="numbering.xml"/>\n'
        '</Relationships>'
    )


def _build_styles_xml() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">\n'
        '  <w:docDefaults>\n'
        '    <w:rPrDefault><w:rPr>\n'
        '      <w:rFonts w:ascii="Malgun Gothic" w:hAnsi="Malgun Gothic" w:eastAsia="맑은 고딕" w:cs="Malgun Gothic" w:hint="eastAsia"/>\n'
        '      <w:sz w:val="22"/><w:szCs w:val="22"/>\n'
        '      <w:lang w:val="ko-KR" w:eastAsia="ko-KR"/>\n'
        '    </w:rPr></w:rPrDefault>\n'
        '    <w:pPrDefault><w:pPr><w:spacing w:after="120" w:line="276" w:lineRule="auto"/></w:pPr></w:pPrDefault>\n'
        '  </w:docDefaults>\n'
        '  <w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>\n'
        '  <w:style w:type="character" w:default="1" w:styleId="DefaultParagraphFont"><w:name w:val="Default Paragraph Font"/><w:uiPriority w:val="1"/><w:semiHidden/><w:unhideWhenUsed/></w:style>\n'
        '  <w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>'
        '<w:pPr><w:spacing w:before="240" w:after="240"/><w:jc w:val="center"/></w:pPr>'
        '<w:rPr><w:b/><w:bCs/><w:sz w:val="40"/><w:szCs w:val="40"/></w:rPr></w:style>\n'
        '  <w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>'
        '<w:pPr><w:keepNext/><w:spacing w:before="240" w:after="120"/><w:outlineLvl w:val="0"/></w:pPr>'
        '<w:rPr><w:b/><w:bCs/><w:sz w:val="32"/><w:szCs w:val="32"/></w:rPr></w:style>\n'
        '  <w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>'
        '<w:pPr><w:keepNext/><w:spacing w:before="200" w:after="100"/><w:outlineLvl w:val="1"/></w:pPr>'
        '<w:rPr><w:b/><w:bCs/><w:sz w:val="28"/><w:szCs w:val="28"/></w:rPr></w:style>\n'
        '  <w:style w:type="paragraph" w:styleId="Heading3"><w:name w:val="heading 3"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>'
        '<w:pPr><w:keepNext/><w:spacing w:before="160" w:after="80"/><w:outlineLvl w:val="2"/></w:pPr>'
        '<w:rPr><w:b/><w:bCs/><w:sz w:val="24"/><w:szCs w:val="24"/></w:rPr></w:style>\n'
        '  <w:style w:type="paragraph" w:styleId="ListParagraph"><w:name w:val="List Paragraph"/><w:basedOn w:val="Normal"/><w:qFormat/><w:pPr><w:ind w:left="720"/></w:pPr></w:style>\n'
        '</w:styles>'
    )


def _build_numbering_xml() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">\n'
        '  <w:abstractNum w:abstractNumId="0"><w:multiLevelType w:val="hybridMultilevel"/>'
        '<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="bullet"/><w:lvlText w:val="•"/><w:lvlJc w:val="left"/>'
        '<w:pPr><w:ind w:left="720" w:hanging="360"/></w:pPr>'
        '<w:rPr><w:rFonts w:ascii="Malgun Gothic" w:hAnsi="Malgun Gothic" w:eastAsia="맑은 고딕" w:hint="eastAsia"/></w:rPr></w:lvl>'
        '</w:abstractNum>\n'
        '  <w:abstractNum w:abstractNumId="1"><w:multiLevelType w:val="hybridMultilevel"/>'
        '<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1."/><w:lvlJc w:val="left"/>'
        '<w:pPr><w:ind w:left="720" w:hanging="360"/></w:pPr></w:lvl>'
        '</w:abstractNum>\n'
        '  <w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>\n'
        '  <w:num w:numId="2"><w:abstractNumId w:val="1"/></w:num>\n'
        '</w:numbering>'
    )


_BOLD_MARKUP = re.compile(r"^(?:\*\*([^*\n]+)\*\*|__([^_\n]+)__)$")


def _inline_runs_xml(text: str, *, bold: bool = False) -> str:
    """OOXML runs preserving Korean text and inline **bold** / __bold__."""
    parts: list[str] = []
    for token in re.split(r"(\*\*[^*\n]+\*\*|__[^_\n]+__)", text):
        if not token:
            continue
        token_bold = bold
        match = _BOLD_MARKUP.fullmatch(token)
        if match:
            token = match.group(1) or match.group(2)
            token_bold = True
        if not token:
            continue
        esc = escape_xml(token)
        props = '<w:b/><w:bCs/>' if token_bold else ''
        rpr = f'<w:rPr>{props}</w:rPr>' if props else ''
        parts.append(f'<w:r>{rpr}<w:t xml:space="preserve">{esc}</w:t></w:r>')
    return "".join(parts)


def _build_table_xml(
    headers: Sequence[str], rows: Sequence[Sequence[str]], *, rich: bool = False
) -> str:
    xml_parts = [
        '<w:tbl>',
        '  <w:tblPr>',
        '    <w:tblW w:w="5000" w:type="pct"/>',
        '    <w:tblBorders>',
        '      <w:top w:val="single" w:sz="4" w:space="0" w:color="CCCCCC"/>',
        '      <w:left w:val="single" w:sz="4" w:space="0" w:color="CCCCCC"/>',
        '      <w:bottom w:val="single" w:sz="4" w:space="0" w:color="CCCCCC"/>',
        '      <w:right w:val="single" w:sz="4" w:space="0" w:color="CCCCCC"/>',
        '      <w:insideH w:val="single" w:sz="4" w:space="0" w:color="CCCCCC"/>',
        '      <w:insideV w:val="single" w:sz="4" w:space="0" w:color="CCCCCC"/>',
        '    </w:tblBorders>',
        '  </w:tblPr>',
    ]
    # Header row
    xml_parts.append('  <w:tr>')
    for cell in headers:
        if rich:
            runs = _inline_runs_xml(str(cell), bold=True)
        else:
            esc = escape_xml(str(cell))
            runs = f'<w:r><w:rPr><w:b/></w:rPr><w:t>{esc}</w:t></w:r>'
        xml_parts.append(
            '    <w:tc><w:tcPr><w:shd w:val="clear" w:color="auto" w:fill="F2F2F2"/></w:tcPr>'
            f'<w:p>{runs}</w:p></w:tc>'
        )
    xml_parts.append('  </w:tr>')

    # Data rows
    for row in rows:
        xml_parts.append('  <w:tr>')
        for cell in row:
            runs = (_inline_runs_xml(str(cell)) if rich
                    else f'<w:r><w:t>{escape_xml(str(cell))}</w:t></w:r>')
            xml_parts.append(f'    <w:tc><w:p>{runs}</w:p></w:tc>')
        xml_parts.append('  </w:tr>')

    xml_parts.append('</w:tbl>')
    return "".join(xml_parts)


def generate_docx_bytes(
    *,
    title: str,
    metadata_fields: Sequence[tuple[str, str]],
    section_title: str,
    body_text: str,
    table_headers: Sequence[str] | None = None,
    table_rows: Sequence[Sequence[str]] | None = None,
    footer_text: str | None = None,
    body_xml: Sequence[str] | None = None,
) -> bytes:
    """Generates valid OOXML DOCX bytes in memory.

    ``body_xml`` lets a caller reuse this package builder with prebuilt body
    paragraphs/numbering/tables (the markdown path below); when omitted the
    original deterministic quote/order composition is unchanged.
    """
    rich = body_xml is not None
    if rich:
        body_parts = list(body_xml) or ['<w:p/>']
    else:
        body_parts = []

        # Title paragraph
        esc_title = escape_xml(title)
        body_parts.append(
            f'<w:p><w:pPr><w:jc w:val="center"/></w:pPr><w:r><w:rPr><w:b/><w:sz w:val="36"/></w:rPr><w:t>{esc_title}</w:t></w:r></w:p>'
        )
        body_parts.append('<w:p/>')

        # Metadata list/paragraphs
        if metadata_fields:
            for k, v in metadata_fields:
                esc_k = escape_xml(k)
                esc_v = escape_xml(v)
                body_parts.append(
                    f'<w:p><w:r><w:rPr><w:b/></w:rPr><w:t>{esc_k}: </w:t></w:r><w:r><w:t>{esc_v}</w:t></w:r></w:p>'
                )
            body_parts.append('<w:p/>')

        # Section title
        esc_sect = escape_xml(section_title)
        body_parts.append(
            f'<w:p><w:r><w:rPr><w:b/><w:sz w:val="28"/></w:rPr><w:t>{esc_sect}</w:t></w:r></w:p>'
        )
        body_parts.append('<w:p/>')

        # Body paragraphs
        for line in body_text.splitlines():
            trimmed = line.rstrip()
            if not trimmed:
                body_parts.append('<w:p/>')
            else:
                esc_line = escape_xml(trimmed)
                body_parts.append(f'<w:p><w:r><w:t>{esc_line}</w:t></w:r></w:p>')
        body_parts.append('<w:p/>')

        # Table if present
        if table_headers and table_rows is not None:
            body_parts.append(_build_table_xml(table_headers, table_rows))
            body_parts.append('<w:p/>')

        # Footer if present
        if footer_text:
            esc_footer = escape_xml(footer_text)
            body_parts.append(
                f'<w:p><w:r><w:rPr><w:i/><w:color w:val="777777"/></w:rPr><w:t>{esc_footer}</w:t></w:r></w:p>'
            )

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:body>'
        + "".join(body_parts)
        + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440"/></w:sectPr>'
        '</w:body>'
        '</w:document>'
    )

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _build_content_types_xml(rich=rich).encode("utf-8"))
        zf.writestr("_rels/.rels", _build_root_rels_xml().encode("utf-8"))
        zf.writestr("word/document.xml", document_xml.encode("utf-8"))
        if rich:
            zf.writestr("word/styles.xml", _build_styles_xml().encode("utf-8"))
            zf.writestr("word/numbering.xml", _build_numbering_xml().encode("utf-8"))
            zf.writestr("word/_rels/document.xml.rels", _build_document_rels_xml().encode("utf-8"))

    return buffer.getvalue()


_MD_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_MD_ORDERED = re.compile(r"^\s*\d+[.)]\s+(.+)$")
_MD_BULLET = re.compile(r"^\s*[-*+]\s+(.+)$")
_MD_TABLE_DELIMITER = re.compile(r"^:?-{3,}:?$")


def _split_markdown_row(line: str) -> list[str] | None:
    text = line.strip()
    if "|" not in text:
        return None
    if text.startswith("|"):
        text = text.removeprefix("|")
    if text.endswith("|") and not text.endswith("\\|"):
        text = text.removesuffix("|")
    cells: list[str] = []
    current: list[str] = []
    index = 0
    while index < len(text):
        char = text[index]
        if char == "\\" and text.startswith("|", index + 1):
            current.append("|")
            index += 2
        elif char == "|":
            cells.append("".join(current).strip())
            current = []
            index += 1
        else:
            current.append(char)
            index += 1
    cells.append("".join(current).strip())
    return cells


def _markdown_table(
    lines: Sequence[str], start: int
) -> tuple[list[str], list[list[str]], int] | None:
    header = _split_markdown_row(lines[start])
    if not header or start + 1 >= len(lines):
        return None
    delimiter = _split_markdown_row(lines[start + 1])
    if (not delimiter or len(delimiter) != len(header)
            or not all(_MD_TABLE_DELIMITER.fullmatch(cell) for cell in delimiter)):
        return None
    rows: list[list[str]] = []
    index = start + 2
    while index < len(lines) and lines[index].strip():
        row = _split_markdown_row(lines[index])
        if row is None or len(row) != len(header):
            return None
        rows.append(row)
        index += 1
    return header, rows, index


def _markdown_block_start(lines: Sequence[str], index: int) -> bool:
    line = lines[index]
    stripped = line.strip()
    return (
        not stripped
        or _MD_HEADING.match(stripped) is not None
        or _MD_ORDERED.match(line) is not None
        or _MD_BULLET.match(line) is not None
        or _markdown_table(lines, index) is not None
    )


def markdown_to_docx_bytes(markdown: str) -> bytes:
    """Convert one AI answer's markdown into a real WordprocessingML package.

    Keeps headings (Word Title/Heading styles), paragraphs, inline **bold**,
    bullet/numbered lists and tables. Korean text defaults to Malgun Gothic
    (eastAsia ``맑은 고딕``) through the package styles part.
    """
    if not isinstance(markdown, str):
        raise DocumentExportError("document_markdown_invalid", "markdown must be text")
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    body_parts: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        if not stripped:
            index += 1
            continue
        table = _markdown_table(lines, index)
        if table is not None:
            headers, rows, index = table
            body_parts.append(_build_table_xml(headers, rows, rich=True))
            body_parts.append('<w:p/>')
            continue
        heading = _MD_HEADING.match(stripped)
        if heading is not None:
            level = len(heading.group(1))
            style = "Title" if level == 1 else "Heading1" if level == 2 else "Heading2" if level == 3 else "Heading3"
            runs = _inline_runs_xml(heading.group(2).strip())
            body_parts.append(f'<w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr>{runs}</w:p>')
            index += 1
            continue
        ordered = _MD_ORDERED.match(line)
        bullet = _MD_BULLET.match(line)
        if ordered is not None or bullet is not None:
            match = ordered if ordered is not None else bullet
            num_id = "2" if ordered is not None else "1"
            runs = _inline_runs_xml(match.group(1).strip())
            body_parts.append(
                '<w:p><w:pPr><w:pStyle w:val="ListParagraph"/>'
                f'<w:numPr><w:ilvl w:val="0"/><w:numId w:val="{num_id}"/></w:numPr>'
                f'</w:pPr>{runs}</w:p>'
            )
            index += 1
            continue
        paragraph_lines = [stripped]
        index += 1
        while index < len(lines) and not _markdown_block_start(lines, index):
            paragraph_lines.append(lines[index].strip())
            index += 1
        runs = _inline_runs_xml(" ".join(paragraph_lines))
        body_parts.append(f'<w:p>{runs}</w:p>')
    return generate_docx_bytes(
        title="",
        metadata_fields=(),
        section_title="",
        body_text="",
        body_xml=body_parts,
    )


def export_outcome_to_file(
    *,
    out_path: Path,
    file_format: str,
    title: str,
    metadata_fields: Sequence[tuple[str, str]],
    section_title: str,
    body_text: str,
    items: Sequence[Sequence[str]],
    total: str,
    markdown_fallback_text: str,
) -> Path:
    """Exports outcome to out_path according to requested file_format."""
    normalized_format = _normalize_export_format(file_format)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if normalized_format == "md":
        out_path.write_text(markdown_fallback_text, encoding="utf-8")
        return out_path

    out_path.write_bytes(
        _outcome_docx_bytes(
            title=title,
            metadata_fields=metadata_fields,
            section_title=section_title,
            body_text=body_text,
            items=items,
            total=total,
        )
    )
    return out_path


def _bounded_display_text(value: str | None, *, limit: int = DOCUMENT_DISPLAY_TEXT_MAX_CHARS) -> str:
    if not isinstance(value, str):
        return ""
    collapsed = " ".join(value.split())
    return collapsed if len(collapsed) <= limit else collapsed[: limit - 1].rstrip() + "…"


@dataclass(frozen=True, slots=True)
class GeneratedDocumentArtifact:
    """Server-side bounded document result for later web/mobile handoff (#2115).

    ``content`` holds the real document bytes but is excluded from ``repr`` and
    never appears in :meth:`public_projection`. Only the private result object
    carries bytes; public JSON stays metadata-only by default (no base64).
    """

    kind: str
    document_type: str
    filename: str
    format: str
    media_type: str
    byte_length: int
    title: str
    summary: str
    content: bytes = field(repr=False)

    def content_bytes(self) -> bytes:
        """Server-side accessor for the bounded document bytes."""
        return bytes(self.content)

    def public_projection(self) -> dict[str, Any]:
        """JSON-safe descriptor for UI/transport consumers — never raw bytes."""
        return {
            "kind": self.kind,
            "document_type": self.document_type,
            "filename": self.filename,
            "format": self.format,
            "media_type": self.media_type,
            "byte_length": self.byte_length,
            "title": self.title,
            "summary": self.summary,
        }


def build_document_artifact(
    *,
    document_type: str,
    file_format: str,
    title: str,
    metadata_fields: Sequence[tuple[str, str]],
    section_title: str,
    body_text: str,
    items: Sequence[Sequence[str]],
    total: str,
    markdown_fallback_text: str,
    summary: str | None = None,
    max_bytes: int = MAX_DOCUMENT_ARTIFACT_BYTES,
) -> GeneratedDocumentArtifact:
    """Produces the in-memory artifact handoff using the deterministic #2016 renderer.

    DOCX/MD semantics are byte-identical to ``export_outcome_to_file``; HWP,
    HWPX, and unknown formats fail closed with the same errors. No filesystem
    access is performed. The result bytes are size-bound by ``max_bytes``
    (module default: conservative 8 MiB).
    """
    if not isinstance(document_type, str) or not document_type.strip():
        raise DocumentExportError(
            "document_artifact_invalid",
            "document_type must be a non-empty product label (e.g. quote, order)",
        )
    if max_bytes <= 0:
        raise DocumentExportError(
            "document_artifact_invalid",
            "max_bytes must be a positive byte bound",
        )

    normalized_format = _normalize_export_format(file_format)
    if normalized_format == "md":
        content = markdown_fallback_text.encode("utf-8")
    else:
        content = _outcome_docx_bytes(
            title=title,
            metadata_fields=metadata_fields,
            section_title=section_title,
            body_text=body_text,
            items=items,
            total=total,
        )

    if len(content) > max_bytes:
        raise DocumentExportError(
            "document_artifact_too_large",
            f"generated {normalized_format} artifact exceeds the in-memory bound",
        )

    display_title = _bounded_display_text(title)
    display_summary = _bounded_display_text(
        summary if summary is not None else _first_content_line(body_text)
    )
    return GeneratedDocumentArtifact(
        kind=DOCUMENT_ARTIFACT_KIND,
        document_type=document_type.strip(),
        filename=safe_document_filename(title, normalized_format),
        format=normalized_format,
        media_type=DOCUMENT_ARTIFACT_MEDIA_TYPES[normalized_format],
        byte_length=len(content),
        title=display_title,
        summary=display_summary,
        content=content,
    )


def _first_content_line(body_text: str) -> str:
    if not isinstance(body_text, str):
        return ""
    for line in body_text.splitlines():
        if line.strip():
            return line
    return ""


__all__ = [
    "SUPPORTED_DOCUMENT_FORMATS",
    "HWPX_EXPORT_DECISION",
    "LEGACY_HWP_EXPORT_DECISION",
    "DOCUMENT_ARTIFACT_KIND",
    "DOCX_MEDIA_TYPE",
    "MD_MEDIA_TYPE",
    "DOCUMENT_ARTIFACT_MEDIA_TYPES",
    "MAX_DOCUMENT_ARTIFACT_BYTES",
    "DocumentExportError",
    "GeneratedDocumentArtifact",
    "build_document_artifact",
    "safe_document_filename",
    "escape_xml",
    "generate_docx_bytes",
    "markdown_to_docx_bytes",
    "export_outcome_to_file",
]
