"""#7811 pinned credentials status palette and original stylesheet consumer contract."""
from collections import Counter
import re
from _support.claw_static import sheet
from _support.calendar_palette import root_declarations, root_token_families, theme_declarations
from css_rules import parse_rules

EXPECTED_TOKENS = {'--credential-slots-chip-bg': '#f6f9fd',
 '--credential-slots-chip-edge': '1px solid #e6ecf4',
 '--credential-slots-chip-text': '#5c6f86',
 '--credential-slots-chip-title-text': '#1d2d45',
 '--credential-slots-dim-text': '#9aa9bb',
 '--credential-slots-error-code-text': '#9b4a50',
 '--credential-slots-provider-tag-bg': '#eef3fb',
 '--credential-slots-provider-tag-text': '#4a6585',
 '--credential-slots-slot-name-caption-text': '#93a2b5',
 '--credential-slots-slot-name-text': '#22344c',
 '--credential-slots-state-bad-text': '#bb4f55',
 '--credential-slots-state-good-text': '#1d936e',
 '--credential-slots-state-idle-dot': '#aab7c7',
 '--credential-slots-state-muted-text': '#8e9bad',
 '--credential-slots-state-warn-dot': '#d99a3d',
 '--credential-slots-state-warn-text': '#b8731b',
 '--credential-slots-table-head-bg': '#f8fafd',
 '--credential-slots-table-head-text': '#6c7e95',
 '--credential-slots-table-hover-bg': '#fafcff',
 '--credential-slots-table-row-edge': '1px solid #eef2f7',
 '--credential-slots-table-shell-edge': '1px solid #e8edf4',
 '--credential-slots-tail-text': '#33455f'}

EXPECTED_CONSUMERS = [('.slot-chip', 'background', 'var(--credential-slots-chip-bg)'),
 ('.slot-chip', 'border', 'var(--credential-slots-chip-edge)'),
 ('.slot-chip', 'color', 'var(--credential-slots-chip-text)'),
 ('.slot-chip strong', 'color', 'var(--credential-slots-chip-title-text)'),
 ('.slot-chip.is-good strong', 'color', 'var(--credential-slots-state-good-text)'),
 ('.slot-chip.is-warn strong', 'color', 'var(--credential-slots-state-warn-text)'),
 ('.table-wrap', 'border', 'var(--credential-slots-table-shell-edge)'),
 ('.slot-table th', 'border-bottom', 'var(--credential-slots-table-row-edge)'),
 ('.slot-table td', 'border-bottom', 'var(--credential-slots-table-row-edge)'),
 ('.slot-table thead th', 'background', 'var(--credential-slots-table-head-bg)'),
 ('.slot-table thead th', 'color', 'var(--credential-slots-table-head-text)'),
 ('.slot-table tbody tr:hover', 'background', 'var(--credential-slots-table-hover-bg)'),
 ('.slot-name', 'color', 'var(--credential-slots-slot-name-text)'),
 ('.slot-name small', 'color', 'var(--credential-slots-slot-name-caption-text)'),
 ('.provider-tag', 'background', 'var(--credential-slots-provider-tag-bg)'),
 ('.provider-tag', 'color', 'var(--credential-slots-provider-tag-text)'),
 ('.state::before', 'background', 'var(--credential-slots-state-idle-dot)'),
 ('.state.good', 'color', 'var(--credential-slots-state-good-text)'),
 ('.state.good::before', 'background', 'var(--credential-slots-state-good-text)'),
 ('.state.warn', 'color', 'var(--credential-slots-state-warn-text)'),
 ('.state.warn::before', 'background', 'var(--credential-slots-state-warn-dot)'),
 ('.state.bad', 'color', 'var(--credential-slots-state-bad-text)'),
 ('.state.bad::before', 'background', 'var(--credential-slots-state-bad-text)'),
 ('.state.idle', 'color', 'var(--credential-slots-state-muted-text)'),
 ('.tail', 'color', 'var(--credential-slots-tail-text)'),
 ('.dim', 'color', 'var(--credential-slots-dim-text)'),
 ('.error-code', 'color', 'var(--credential-slots-error-code-text)'),
 ('.error-count', 'color', 'var(--credential-slots-state-muted-text)')]

def test_family_roster_hash_and_original_color_values():
    groups=root_token_families()
    assert groups["--credential-slots"]==set(EXPECTED_TOKENS)
    roots=root_declarations()
    for name,value in EXPECTED_TOKENS.items():
        assert roots.get(name)==value,(name,value)
    for theme in ("light","dark","padiem-glass","cinematic","padiem-home"):
        assert not set(theme_declarations(theme)).intersection(EXPECTED_TOKENS),theme

def test_exact_original_selector_property_and_role_ownership():
    rules=parse_rules(sheet("credential-slots.css"))
    actual=[(selector,prop,val)
        for rule in rules for selector in rule.selectors
        for prop,val in rule.declarations.items() if "var(--credential-slots-" in val]
    assert Counter(actual)==Counter(EXPECTED_CONSUMERS)
    assert len(actual)==len(EXPECTED_CONSUMERS)

def test_no_remaining_unthemed_colors_or_important():
    rules=parse_rules(sheet("credential-slots.css"))
    raw=re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(",re.I)
    for rule in rules:
        for prop,val in rule.declarations.items():
            assert "!important" not in val,(rule.selectors,prop,val)
            if not prop.startswith("--") and not any("data-theme" in x for x in rule.selectors):
                assert not raw.search(val),(rule.selectors,prop,val)
