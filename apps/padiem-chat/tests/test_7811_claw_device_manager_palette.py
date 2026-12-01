"""#7811: pin the original claw-device-manager palette and each consuming declaration."""

from _support.calendar_palette import THEMES, root_declarations, root_token_families, theme_declarations
from _support.claw_static import sheet
from css_rules import parse_rules

PALETTE = {'--claw-device-manager-selected-edge': '#19756b',
 '--pc-device-panel-shadow': '0 7px 30px rgba(20,51,73,.06)',
 '--pc-pairing-active-text': '#11685f'}
CONSUMERS = [('.claw-device-manager-panel', 'box-shadow', 'var(--pc-device-panel-shadow)'),
 ('.claw-device-manager-state[data-state="CONNECTED"]',
  'color',
  'var(--pc-pairing-active-text)'),
 ('.claw-device-manager-select[aria-pressed="true"]',
  'border-color',
  'var(--claw-device-manager-selected-edge)')]


def test_original_colors_live_in_the_canonical_palette():
    root = root_declarations()
    assert {name: root[name] for name in PALETTE} == PALETTE
    assert set(PALETTE).issubset(set().union(*root_token_families().values()))
    for theme in THEMES:
        assert PALETTE.keys().isdisjoint(theme_declarations(theme)), theme


def test_each_original_paint_reads_its_token_in_the_same_rule():
    rules = parse_rules(sheet('claw-device-manager.css'))
    for selector, prop, value in CONSUMERS:
        actual = [rule.declarations[prop] for rule in rules
                  if selector in rule.selectors and prop in rule.declarations and rule.media is None]
        assert actual.count(value) == 1, (selector, prop, actual)
