"""#7811: pin the original util-excel palette and each consuming declaration."""

from _support.calendar_palette import THEMES, root_declarations, root_token_families, theme_declarations
from _support.claw_static import sheet
from css_rules import parse_rules

PALETTE = {'--util-excel-edge-fallback': '#d5d9e0', '--util-excel-header-fallback': '#f4f6f9'}
CONSUMERS = [('.util-excel-sheet',
  'border',
  '1px solid var(--input-border, var(--util-excel-edge-fallback))'),
 ('.util-excel-summary-row',
  'border',
  '1px solid var(--input-border, var(--util-excel-edge-fallback))'),
 ('.util-excel-table th',
  'border',
  '1px solid var(--input-border, var(--util-excel-edge-fallback))'),
 ('.util-excel-table td',
  'border',
  '1px solid var(--input-border, var(--util-excel-edge-fallback))'),
 ('.util-excel-table th',
  'background',
  'var(--surface-muted, var(--util-excel-header-fallback))')]


def test_original_colors_live_in_the_canonical_palette():
    root = root_declarations()
    assert {name: root[name] for name in PALETTE} == PALETTE
    assert set(PALETTE).issubset(set().union(*root_token_families().values()))
    for theme in THEMES:
        assert PALETTE.keys().isdisjoint(theme_declarations(theme)), theme


def test_each_original_paint_reads_its_token_in_the_same_rule():
    rules = parse_rules(sheet('util-excel.css'))
    for selector, prop, value in CONSUMERS:
        actual = [rule.declarations[prop] for rule in rules
                  if selector in rule.selectors and prop in rule.declarations and rule.media is None]
        assert actual.count(value) == 1, (selector, prop, actual)
