"""#7811 sidebar-section-polish.css token contract (261129)."""
from collections import Counter
import re
from _support.claw_static import sheet
from _support.calendar_palette import root_declarations, root_token_families, theme_declarations
from css_rules import parse_rules

EXPECTED_TOKENS = {
    '--sidebar-section-polish-row-bg': 'rgba(255, 255, 255, .10)',
    '--sidebar-section-polish-row-hover-bg': 'rgba(255, 255, 255, .16)',
    '--sidebar-section-polish-row-current-bg': 'rgba(255, 255, 255, .20)',
    '--sidebar-section-polish-toggle-hover-bg': 'rgba(255,255,255,.12)',
}

EXPECTED_CONSUMERS = [
    ('.sidebar .sidebar-section-toggle:hover', 'background', 'var(--sidebar-section-polish-toggle-hover-bg)'),
    ('.sidebar .sidebar-section-toggle:focus-visible', 'background', 'var(--sidebar-section-polish-toggle-hover-bg)'),
    ('html body .app-shell .sidebar :is(.project-row, .history-row)', 'background', 'var(--sidebar-section-polish-row-bg)'),
]


def test_family_roster_hash_and_original_color_values():
    groups = root_token_families()
    legacy_roles = {name for name in groups["--sidebar"]
                    if name.startswith("--sidebar-section-polish-")}
    assert legacy_roles == set(EXPECTED_TOKENS)
    roots = root_declarations()
    for name, value in EXPECTED_TOKENS.items():
        assert roots.get(name) == value, (name, value)
    for theme in ("light", "dark", "padiem-glass", "cinematic", "padiem-home"):
        assert not set(theme_declarations(theme)).intersection(EXPECTED_TOKENS), theme


def test_exact_remaining_selector_property_and_role_ownership():
    rules = parse_rules(sheet("sidebar-unified.css"))
    rules += parse_rules(sheet("sidebar-section-controls.css"))
    actual = [(selector, prop, val)
              for rule in rules for selector in rule.selectors
              for prop, val in rule.declarations.items() if "var(--sidebar-section-polish-" in val]
    assert Counter(actual) == Counter(EXPECTED_CONSUMERS)
    assert len(actual) == len(EXPECTED_CONSUMERS)

    row_selector = "html body .app-shell .sidebar :is(.project-row, .history-row)"
    unified_row, = (rule for rule in parse_rules(sheet("sidebar-unified.css"))
                    if rule.selectors == [row_selector])
    assert unified_row.declarations["background"] == "var(--sidebar-section-polish-row-bg)"
    assert sum(rule.selectors == [row_selector]
               for rule in parse_rules(sheet("sidebar-unified.css"))) == 1


def test_no_remaining_unthemed_colors():
    rules = parse_rules(sheet("sidebar-unified.css"))
    rules += parse_rules(sheet("sidebar-section-controls.css"))
    raw = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(", re.I)
    for rule in rules:
        for prop, val in rule.declarations.items():
            if not prop.startswith("--") and not any("data-theme" in x for x in rule.selectors):
                assert not raw.search(val), (rule.selectors, prop, val)
