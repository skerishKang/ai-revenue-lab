"""Shipped reads for the first-load font path contract (#9565).

Raw file reads live here; the test module keeps its contracts about what the
browser is asked to do, not about file bytes.
"""
from __future__ import annotations

import re
from pathlib import Path

from _support import claw_static

_FRONT_WORKER = Path(__file__).resolve().parents[3] / "padiem-chat-front" / "worker.mjs"


def index_html() -> str:
    return claw_static.sheet("index.html")


def foundation_css() -> str:
    return claw_static.sheet("padiem-foundation.css")


def front_csp_sources(directive: str) -> set[str]:
    """Hosts the front Worker's Content-Security-Policy lists for one directive."""
    text = _FRONT_WORKER.read_text(encoding="utf-8")
    policy = re.search(r"const CSP_REPORT_ONLY = `([^`]+)`", text)
    assert policy, "front worker no longer declares CSP_REPORT_ONLY"
    for part in policy.group(1).split(";"):
        tokens = part.split()
        if tokens and tokens[0] == directive:
            return set(tokens[1:])
    raise AssertionError(f"CSP has no {directive} directive")
