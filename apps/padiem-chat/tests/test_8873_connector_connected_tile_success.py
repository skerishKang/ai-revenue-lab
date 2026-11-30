"""Connected connector tiles share the existing success ink without new CSS rules."""

from pathlib import Path
import re


STATIC = Path(__file__).resolve().parents[1] / "static"


def test_connected_tile_uses_existing_success_rule() -> None:
    css = (STATIC / "standalone-views.css").read_text(encoding="utf-8")
    selector = (
        '#connectorsViewBody .capability-card[data-connector-status="connected"]'
    )
    rule = re.search(
        re.escape(selector + " .capability-workspace,")
        + r"\s*"
        + re.escape(selector + " .connector-tile-status")
        + r"\s*\{([^{}]*)\}",
        css,
    )
    assert rule is not None
    assert re.search(r"color\s*:\s*var\(--standalone-connected-text\)\s*;", rule.group(1))
    assert "!important" not in rule.group(1)


def test_connected_state_is_derived_from_authoritative_card_status() -> None:
    js = (STATIC / "connector-pages.js").read_text(encoding="utf-8")
    assert 'if (raw === "connected") return "connected";' in js
    assert 'const text = statusText(card);' in js
    assert 'if (line.textContent !== text) line.textContent = text;' in js
