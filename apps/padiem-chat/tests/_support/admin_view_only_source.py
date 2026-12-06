"""#9555 0단계: 관리자 화면 원문 읽기(#8060 — _support가 읽고 시험은 단언한다)."""
from __future__ import annotations

from pathlib import Path

STATIC = Path(__file__).resolve().parents[2] / "static"


def admin_html() -> str:
    return (STATIC / "admin.html").read_text(encoding="utf-8")


def admin_models_html() -> str:
    return (STATIC / "admin-models.html").read_text(encoding="utf-8")


def admin_js() -> str:
    return (STATIC / "admin.js").read_text(encoding="utf-8")


def admin_view_only_js() -> str:
    return (STATIC / "admin-view-only.js").read_text(encoding="utf-8")


def admin_models_js() -> str:
    return (STATIC / "admin-models.js").read_text(encoding="utf-8")


def admin_ops_js() -> str:
    return (STATIC / "admin-ops.js").read_text(encoding="utf-8")


def admin_ops_news_js() -> str:
    return (STATIC / "admin-ops-news.js").read_text(encoding="utf-8")


def admin_ops_scores_js() -> str:
    return (STATIC / "admin-ops-scores.js").read_text(encoding="utf-8")
