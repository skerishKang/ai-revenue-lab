"""#7811 claw-local-handoff.css token contract (261129)."""
from collections import Counter
import re

from _support.calendar_palette import root_declarations, root_token_families, theme_declarations
from _support.claw_static import sheet
from css_rules import parse_rules

EXPECTED_TOKENS = {
    "--claw-local-handoff-connected-ink": "#0f766e",
    "--claw-local-handoff-pairing-ink": "#1d4ed8",
    "--claw-local-handoff-attention-ink": "#b45309",
    "--claw-local-handoff-cta-ink": "#fff",
}

EXPECTED_CONSUMERS = [
    ('.claw-local-state[data-state="CONNECTED"]', "color", "var(--claw-local-handoff-connected-ink)"),
    ('.claw-local-state[data-state="PAIRING"]', "color", "var(--claw-local-handoff-pairing-ink)"),
    ('.claw-local-state[data-state="OFFLINE"]', "color", "var(--claw-local-handoff-attention-ink)"),
    ('.claw-local-state[data-state="REVOKED"]', "color", "var(--claw-local-handoff-attention-ink)"),
    ('.claw-local-state[data-state="ACTION_REQUIRED"]', "color", "var(--claw-local-handoff-attention-ink)"),
    (".claw-local-cta", "color", "var(--claw-local-handoff-cta-ink)"),
]


def test_family_roster_hash_and_original_values():
    groups = root_token_families()
    assert groups["--claw-local-handoff"] == set(EXPECTED_TOKENS)
    roots = root_declarations()
    for name, value in EXPECTED_TOKENS.items():
        assert roots.get(name) == value, (name, value)
    for theme in ("light", "dark", "padiem-glass", "cinematic", "padiem-home"):
        assert not set(theme_declarations(theme)).intersection(EXPECTED_TOKENS), theme


def test_exact_original_selector_property_and_role_ownership():
    rules = parse_rules(sheet("claw-local-handoff.css"))
    actual = [
        (selector, prop, value)
        for rule in rules
        for selector in rule.selectors
        for prop, value in rule.declarations.items()
        if "var(--claw-local-handoff-" in value
    ]
    assert Counter(actual) == Counter(EXPECTED_CONSUMERS)
    assert len(actual) == len(EXPECTED_CONSUMERS)


def test_no_remaining_unthemed_colors():
    rules = parse_rules(sheet("claw-local-handoff.css"))
    raw = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(", re.I)
    for rule in rules:
        for prop, value in rule.declarations.items():
            if not prop.startswith("--") and not any("data-theme" in selector for selector in rule.selectors):
                assert not raw.search(value), (rule.selectors, prop, value)
