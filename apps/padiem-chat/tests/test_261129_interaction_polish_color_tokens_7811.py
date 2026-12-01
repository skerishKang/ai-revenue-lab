"""#7811 interaction-polish.css token contract (261129)."""
from collections import Counter
import re
from _support.claw_static import sheet
from _support.calendar_palette import root_declarations, root_token_families, theme_declarations
from css_rules import parse_rules

EXPECTED_TOKENS = {
    '--interaction-polish-soft-shadow': '0 8px 30px rgba(0,0,0,.08)',
    '--interaction-polish-jump-edge': 'rgba(45, 69, 87, .18)',
    '--interaction-polish-jump-ink': '#25333e',
    '--interaction-polish-jump-shadow': '0 8px 22px rgba(28, 38, 49, .16), inset 0 1px 0 rgba(255, 255, 255, .82)',
    '--interaction-polish-jump-hover-bg': 'rgba(255, 255, 255, .92)',
    '--interaction-polish-jump-focus-edge': 'rgba(79, 134, 173, .55)',
}

EXPECTED_CONSUMERS = [
    ('.composer[data-interaction-phase]:not([data-interaction-phase="idle"])', 'box-shadow', '0 0 0 2px color-mix(in srgb, var(--accent) 10%, transparent), var(--shadow-soft, var(--interaction-polish-soft-shadow))'),
    ('.conversation-jump', 'border', '1px solid var(--interaction-polish-jump-edge)'),
    ('.conversation-jump', 'color', 'var(--interaction-polish-jump-ink)'),
    ('.conversation-jump', 'box-shadow', 'var(--interaction-polish-jump-shadow)'),
    ('.conversation-jump:hover', 'background', 'var(--interaction-polish-jump-hover-bg)'),
    ('.conversation-jump:focus-visible', 'outline', '3px solid var(--interaction-polish-jump-focus-edge)'),
]


def test_family_roster_hash_and_original_color_values():
    groups = root_token_families()
    assert groups["--interaction-polish"] == set(EXPECTED_TOKENS)
    roots = root_declarations()
    for name, value in EXPECTED_TOKENS.items():
        assert roots.get(name) == value, (name, value)
    for theme in ("light", "dark", "padiem-glass", "cinematic", "padiem-home"):
        assert not set(theme_declarations(theme)).intersection(EXPECTED_TOKENS), theme


def test_exact_original_selector_property_and_role_ownership():
    rules = parse_rules(sheet("interaction-polish.css"))
    actual = [(selector, prop, val)
              for rule in rules for selector in rule.selectors
              for prop, val in rule.declarations.items() if "var(--interaction-polish-" in val]
    assert Counter(actual) == Counter(EXPECTED_CONSUMERS)
    assert len(actual) == len(EXPECTED_CONSUMERS)


def test_no_remaining_unthemed_colors():
    rules = parse_rules(sheet("interaction-polish.css"))
    raw = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(", re.I)
    for rule in rules:
        for prop, val in rule.declarations.items():
            if not prop.startswith("--") and not any("data-theme" in x for x in rule.selectors):
                assert not raw.search(val), (rule.selectors, prop, val)
