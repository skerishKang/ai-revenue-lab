"""#7811 claw-connection-guide.css token contract (261129)."""
from collections import Counter
import re

from _support.calendar_palette import root_declarations, root_token_families, theme_declarations
from _support.claw_static import sheet
from css_rules import parse_rules

EXPECTED_TOKENS = {
    "--claw-connection-guide-surface": "var(--card-bg, #101827)",
    "--claw-connection-guide-shadow": "0 24px 72px rgba(0,0,0,.34)",
    "--claw-connection-guide-backdrop": "rgba(3,8,18,.64)",
    "--claw-connection-guide-continue-ink": "#fff",
}

EXPECTED_CONSUMERS = [
    (".claw-connection-guide", "background", "var(--claw-connection-guide-surface)"),
    (".claw-connection-guide", "box-shadow", "var(--claw-connection-guide-shadow)"),
    (".claw-connection-guide::backdrop", "background", "var(--claw-connection-guide-backdrop, rgba(3,8,18,.64))"),
    (".claw-connection-guide-continue", "color", "var(--claw-connection-guide-continue-ink)"),
]


def test_family_roster_hash_and_original_values():
    groups = root_token_families()
    assert groups["--claw-connection-guide"] == set(EXPECTED_TOKENS)
    roots = root_declarations()
    for name, value in EXPECTED_TOKENS.items():
        assert roots.get(name) == value, (name, value)
    for theme in ("light", "dark", "padiem-glass", "cinematic", "padiem-home"):
        assert not set(theme_declarations(theme)).intersection(EXPECTED_TOKENS), theme


def test_exact_original_selector_property_and_role_ownership():
    rules = parse_rules(sheet("claw-connection-guide.css"))
    actual = [
        (selector, prop, value)
        for rule in rules
        for selector in rule.selectors
        for prop, value in rule.declarations.items()
        if "var(--claw-connection-guide-" in value
    ]
    assert Counter(actual) == Counter(EXPECTED_CONSUMERS)
    assert len(actual) == len(EXPECTED_CONSUMERS)


def test_only_required_backdrop_fallback_remains():
    rules = parse_rules(sheet("claw-connection-guide.css"))
    raw = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(", re.I)
    remaining = [
        (selector, prop, value)
        for rule in rules
        for selector in rule.selectors
        for prop, value in rule.declarations.items()
        if not prop.startswith("--")
        and not any("data-theme" in selector for selector in rule.selectors)
        and raw.search(value)
    ]
    assert remaining == [
        (
            ".claw-connection-guide::backdrop",
            "background",
            "var(--claw-connection-guide-backdrop, rgba(3,8,18,.64))",
        )
    ]
