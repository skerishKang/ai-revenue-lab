"""Validation for text passed to an authenticated PC session."""
from __future__ import annotations


def valid_shell_input_text(text: object, *, max_chars: int | None) -> bool:
    if (not isinstance(text, str) or (max_chars is not None and len(text) > max_chars)
            or any(ord(ch) < 32 and ch not in "\t\n" for ch in text)):
        return False
    try:
        text.encode("utf-8")
    except UnicodeError:
        return False
    return True
