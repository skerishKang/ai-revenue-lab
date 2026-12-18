"""Shipped-source accessors for veil token contracts (#8060).

Raw reads live here. The tests keep every assertion unchanged.
"""
from __future__ import annotations

from pathlib import Path

_STATIC = Path(__file__).resolve().parents[2] / "static"


def read(path) -> str:
    return Path(path).read_text(encoding="utf-8")


def read_static(name: str) -> str:
    return (_STATIC / name).read_text(encoding="utf-8")


def tokens_css() -> str:
    return (_STATIC / "padiem-tokens.css").read_text(encoding="utf-8")


def index_html() -> str:
    return (_STATIC / "index.html").read_text(encoding="utf-8")


def admin_models_css() -> str:
    return (_STATIC / "admin-models.css").read_text(encoding="utf-8")


def util_menu_css() -> str:
    return (_STATIC / "util-menu.css").read_bytes().decode("utf-8", errors="replace")


def util_app_css() -> str:
    return (_STATIC / "util-app.css").read_bytes().decode("utf-8", errors="replace")


def glass_portrait_css() -> str:
    return (_STATIC / "padiem-glass-portrait.css").read_bytes().decode(
        "utf-8", errors="replace"
    )
