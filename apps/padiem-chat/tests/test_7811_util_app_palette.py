"""#7811: pin the original util-app palette and each consuming declaration."""

from _support.calendar_palette import THEMES, root_declarations, root_token_families, theme_declarations
from _support.claw_static import sheet
from css_rules import parse_rules

PALETTE = {'--util-app-meeting-hover-surface': 'rgba(255, 255, 255, 0.82)',
 '--util-brand-soft-fallback': 'rgba(52, 104, 214, .10)',
 '--util-tools-on-accent': '#fff'}
CONSUMERS = [('.util-card-icon', 'background', 'var(--brand-soft, var(--util-brand-soft-fallback))'),
 ('.util-meeting-capture-entry:hover', 'background', 'var(--util-app-meeting-hover-surface)')]

# #9566 PR2: the selected chip paint now comes from the common frame sheet.
FRAME_CONSUMERS = [('.tool-chip[aria-selected="true"]', 'color', 'var(--accent-contrast)')]


def test_original_colors_live_in_the_canonical_palette():
    root = root_declarations()
    assert {name: root[name] for name in PALETTE} == PALETTE
    assert set(PALETTE).issubset(set().union(*root_token_families().values()))
    for theme in THEMES:
        assert PALETTE.keys().isdisjoint(theme_declarations(theme)), theme


def test_each_original_paint_reads_its_token_in_the_same_rule():
    rules = parse_rules(sheet('util-app.css'))
    for selector, prop, value in CONSUMERS:
        actual = [rule.declarations[prop] for rule in rules
                  if selector in rule.selectors and prop in rule.declarations and rule.media is None]
        assert actual.count(value) == 1, (selector, prop, actual)
    frame_rules = parse_rules(sheet('tool-frame.css'))
    for selector, prop, value in FRAME_CONSUMERS:
        actual = [rule.declarations[prop] for rule in frame_rules
                  if selector in rule.selectors and prop in rule.declarations and rule.media is None]
        assert actual.count(value) == 1, (selector, prop, actual)
