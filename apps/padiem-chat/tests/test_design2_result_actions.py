"""Design repair group 2: result controls keep one consistent two-column layout.

The existing util-tools.css selector contract is checked without adding CSS rules.
"""
from pathlib import Path

from css_rules import declaration, find_rules_with_selector, parse_rules

SHEET = Path(__file__).resolve().parents[1] / "static" / "util-tools.css"


def _rule(selector: str):
    rules = find_rules_with_selector(parse_rules(SHEET.read_text(encoding="utf-8")), selector)
    assert rules, selector
    return rules[0]


def test_result_buttons_share_two_even_columns():
    row = _rule(".util-result-actions")
    assert declaration(row, "display") == "grid"
    assert declaration(row, "grid-template-columns") == "repeat(2, minmax(0, 1fr))"
    assert declaration(row, "gap") == "8px"
    buttons = _rule(".util-result-button")
    assert declaration(buttons, "width") == "100%"
    assert declaration(buttons, "min-width") == "0"
    assert declaration(buttons, "min-height") == "44px"


def test_disabled_result_actions_are_neutral_not_primary():
    disabled = _rule(".util-result-button:disabled")
    assert declaration(disabled, "background") == "var(--panel)"
    assert declaration(disabled, "border-color") == "var(--line)"
    assert declaration(disabled, "color") == "var(--muted)"
    assert declaration(disabled, "cursor") == "not-allowed"
