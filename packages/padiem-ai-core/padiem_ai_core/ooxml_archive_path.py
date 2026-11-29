"""Validate a file-backed OOXML package through the canonical archive gate."""
from __future__ import annotations

from pathlib import Path

from .document_normalization import validate_ooxml_archive
from .document_semantics import DocumentNormalizationError


def validate_ooxml_archive_path(path: object) -> None:
    try:
        source = Path(path)
        source.stat()
    except (OSError, TypeError, ValueError) as exc:
        raise DocumentNormalizationError(
            "ooxml_archive_size", "OOXML archive size is out of bounds."
        ) from exc
    try:
        with source.open("rb") as handle:
            validate_ooxml_archive(handle)
    except DocumentNormalizationError:
        raise
    except (OSError, ValueError) as exc:
        raise DocumentNormalizationError(
            "ooxml_malformed", "Malformed OOXML ZIP archive."
        ) from exc


__all__ = ["validate_ooxml_archive_path"]
