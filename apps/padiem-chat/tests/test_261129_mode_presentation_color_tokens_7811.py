"""#7811 mode-presentation.css token contract (261129)."""
from collections import Counter
import re
from _support.claw_static import sheet
from _support.calendar_palette import root_declarations, root_token_families, theme_declarations
from css_rules import parse_rules

EXPECTED_TOKENS = {
    '--mode-presentation-pill-bg': 'rgba(255, 255, 255, .68)',
    '--mode-presentation-panel-shadow': '0 20px 60px rgba(0, 0, 0, .18)',
    '--mode-presentation-state-neutral-bg': 'rgba(127, 127, 127, .12)',
    '--mode-presentation-state-available-bg': 'rgba(79, 134, 173, .14)',
    '--mode-presentation-state-muted-bg': 'rgba(127, 127, 127, .08)',
    '--mode-presentation-option-hover-shadow': '0 4px 12px rgba(0, 0, 0, .08)',
    '--mode-presentation-credential-bg': 'rgba(127, 127, 127, .06)',
    '--mode-presentation-field-bg': 'rgba(255, 255, 255, .8)',
    '--mode-presentation-save-ink': '#fff',
    '--mode-presentation-danger-ink': '#b3261e',
}

EXPECTED_CONSUMERS = [
    ('.model-pill[data-mode-control="true"]', 'background', 'var(--mode-presentation-pill-bg)'),
    ('.mode-presentation-panel', 'box-shadow', 'var(--mode-presentation-panel-shadow), inset 0 -18px 18px -12px color-mix(in srgb, var(--text) 28%, transparent)'),
    ('.mode-option-state', 'background', 'var(--mode-presentation-state-neutral-bg)'),
    ('.mode-option-state--available', 'background', 'var(--mode-presentation-state-available-bg)'),
    ('.mode-option-state--upgrade', 'background', 'var(--mode-presentation-state-neutral-bg)'),
    ('.mode-option-state--unavailable', 'background', 'var(--mode-presentation-state-muted-bg)'),
    ('.mode-option:not(:disabled):not([aria-pressed="true"]):hover', 'box-shadow', 'var(--mode-presentation-option-hover-shadow)'),
    ('.mode-custom-credential', 'background', 'var(--mode-presentation-credential-bg)'),
    ('.mode-custom-key-input', 'background', 'var(--mode-presentation-field-bg)'),
    ('.mode-custom-select', 'background', 'var(--mode-presentation-field-bg)'),
    ('.mode-custom-action', 'background', 'var(--mode-presentation-field-bg)'),
    ('.mode-custom-retry', 'background', 'var(--mode-presentation-field-bg)'),
    ('.mode-custom-save', 'color', 'var(--mode-presentation-save-ink)'),
    ('.mode-custom-delete', 'color', 'var(--mode-presentation-danger-ink)'),
    ('.mode-custom-status[data-state="expired"]', 'color', 'var(--mode-presentation-danger-ink)'),
    ('.mode-custom-status[data-state="unavailable"]', 'color', 'var(--mode-presentation-danger-ink)'),
    ('.mode-custom-message[data-state="error"]', 'color', 'var(--mode-presentation-danger-ink)'),
]


def test_family_roster_hash_and_original_color_values():
    groups = root_token_families()
    assert groups["--mode-presentation"] == set(EXPECTED_TOKENS)
    roots = root_declarations()
    for name, value in EXPECTED_TOKENS.items():
        assert roots.get(name) == value, (name, value)
    for theme in ("light", "dark", "padiem-glass", "cinematic", "padiem-home"):
        assert not set(theme_declarations(theme)).intersection(EXPECTED_TOKENS), theme


def test_exact_original_selector_property_and_role_ownership():
    rules = parse_rules(sheet("mode-presentation.css"))
    actual = [(selector, prop, val)
              for rule in rules for selector in rule.selectors
              for prop, val in rule.declarations.items() if "var(--mode-presentation-" in val]
    assert Counter(actual) == Counter(EXPECTED_CONSUMERS)
    assert len(actual) == len(EXPECTED_CONSUMERS)


def test_no_remaining_unthemed_colors():
    rules = parse_rules(sheet("mode-presentation.css"))
    raw = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(", re.I)
    for rule in rules:
        for prop, val in rule.declarations.items():
            if not prop.startswith("--") and not any("data-theme" in x for x in rule.selectors):
                assert not raw.search(val), (rule.selectors, prop, val)
