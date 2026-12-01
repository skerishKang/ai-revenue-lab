"""#7811: pin the original chat-pc-session palette and each consuming declaration."""

from _support.calendar_palette import THEMES, root_declarations, root_token_families, theme_declarations
from _support.claw_static import sheet
from css_rules import parse_rules

PALETTE = {'--chat-pc-session-focus-fallback': '#58a6ff',
 '--chat-pc-session-output-wash': 'rgba(0, 0, 0, .15)'}
CONSUMERS = [('.pc-session-card :focus-visible',
  'outline',
  '2px solid var(--primary-500, var(--chat-pc-session-focus-fallback))'),
 ('.pc-session-output', 'background', 'var(--chat-pc-session-output-wash)')]


def test_original_colors_live_in_the_canonical_palette():
    root = root_declarations()
    assert {name: root[name] for name in PALETTE} == PALETTE
    assert set(PALETTE).issubset(set().union(*root_token_families().values()))
    for theme in THEMES:
        assert PALETTE.keys().isdisjoint(theme_declarations(theme)), theme


def test_each_original_paint_reads_its_token_in_the_same_rule():
    rules = parse_rules(sheet('chat-pc-session.css'))
    for selector, prop, value in CONSUMERS:
        actual = [rule.declarations[prop] for rule in rules
                  if selector in rule.selectors and prop in rule.declarations and rule.media is None]
        assert actual.count(value) == 1, (selector, prop, actual)
