"""Shipped CSS accessors for the glass Connectors card contract (#8022, #8060).

Raw reads live here. The tests keep every assertion unchanged.
"""
from __future__ import annotations

from pathlib import Path

_STATIC = Path(__file__).resolve().parents[2] / "static"


def standalone_views_css() -> str:
    return (_STATIC / "standalone-views.css").read_bytes().decode(
        "utf-8", errors="replace"
    )


def capability_nav_css() -> str:
    return (_STATIC / "capability-nav.css").read_bytes().decode(
        "utf-8", errors="replace"
    )


def padiem_tokens_css() -> str:
    return (_STATIC / "padiem-tokens.css").read_bytes().decode(
        "utf-8", errors="replace"
    )
