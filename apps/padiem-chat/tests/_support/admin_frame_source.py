"""#9555 PR1: 관리자 공통 틀 원문 읽기(#8060 — _support가 읽고 시험은 단언한다)."""
from __future__ import annotations

from pathlib import Path

STATIC = Path(__file__).resolve().parents[2] / "static"


def admin_html() -> str:
    return (STATIC / "admin.html").read_text(encoding="utf-8")


def admin_models_html() -> str:
    return (STATIC / "admin-models.html").read_text(encoding="utf-8")


def credential_slots_html() -> str:
    return (STATIC / "credential-slots.html").read_text(encoding="utf-8")


def admin_metrics_html() -> str:
    return (STATIC / "admin-metrics.html").read_text(encoding="utf-8")


def admin_frame_css() -> str:
    return (STATIC / "admin-frame.css").read_text(encoding="utf-8")


def admin_pages_js() -> str:
    return (STATIC / "admin-pages.js").read_text(encoding="utf-8")


def admin_js() -> str:
    return (STATIC / "admin.js").read_text(encoding="utf-8")
