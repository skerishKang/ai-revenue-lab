"""Friendly names and confirmation details for PC file writes.

The Engine uses these labels before a write question; the Chat Worker uses the
same unsupported-format labels for its own defense-in-depth refusal.
"""
from __future__ import annotations

from typing import Any

_UNSUPPORTED_FORMATS = {
    ".pdf": "PDF 문서",
    ".hwp": "한글 문서",
    ".hwpx": "한글 문서",
    ".pptx": "파워포인트 문서",
    ".doc": "예전 워드 문서",
    ".ppt": "예전 파워포인트 문서",
    ".xls": "예전 엑셀 문서",
}
_DOCX_LABEL = "워드 문서(.docx)"
_XLSX_LABEL = "엑셀 문서(.xlsx)"
_CARD_DETAIL_SUFFIXES = (".docx", ".xlsx")


def write_suffix(path: Any) -> str:
    """Return the lower-case extension, including the dot, or an empty string."""
    if not isinstance(path, str):
        return ""
    name = path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    if "." not in name:
        return ""
    return "." + name.rsplit(".", 1)[-1].lower()


def unsupported_write_format_label(path: Any) -> str | None:
    """Friendly label for a write suffix this tool cannot make, else None."""
    suffix = write_suffix(path)
    base = _UNSUPPORTED_FORMATS.get(suffix)
    return f"{base}({suffix})" if base else None


def write_format_label(path: Any) -> str:
    """Friendly format label for the confirmation card."""
    suffix = write_suffix(path)
    if suffix == ".docx":
        return _DOCX_LABEL
    if suffix == ".xlsx":
        return _XLSX_LABEL
    unsupported = _UNSUPPORTED_FORMATS.get(suffix)
    if unsupported:
        return f"{unsupported}({suffix})"
    if suffix in (".txt", ".md", ".csv", ".json", ".ps1"):
        return f"글 파일({suffix})"
    return "글 파일"


def suggested_docx_path(path: str) -> str:
    """Same folder and base name with a .docx suffix."""
    suffix = write_suffix(path)
    if not suffix:
        return path + ".docx"
    return path[: -len(suffix)] + ".docx"


def write_card_details(path: str) -> str:
    """The three easy words shown on a write confirmation card."""
    text = path.replace("\\", "/")
    parts = text.rsplit("/", 1)
    name = parts[-1]
    if len(parts) == 2:
        folder = parts[0] or "/"
    else:
        folder = "현재 폴더"
    stem = name.rsplit(".", 1)[0] if "." in name else name
    return f"파일 이름: {stem}\n폴더: {folder}\n형식: {write_format_label(path)}"


def write_card_details_for(path: Any) -> str:
    """Card details only for the document formats that show them."""
    if not isinstance(path, str):
        return ""
    if write_suffix(path) not in _CARD_DETAIL_SUFFIXES:
        return ""
    return "\n\n" + write_card_details(path)


__all__ = [
    "suggested_docx_path",
    "unsupported_write_format_label",
    "write_card_details",
    "write_card_details_for",
    "write_format_label",
    "write_suffix",
]
