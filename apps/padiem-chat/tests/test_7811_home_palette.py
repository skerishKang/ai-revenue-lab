"""#7811: the standalone Home keeps its original accent ink and focus ring."""

from _support.calendar_palette import THEMES, root_declarations, root_token_families, theme_declarations
from _support.claw_static import sheet
from css_rules import parse_rules

PALETTE = {
    "--home-on-accent": "#fff",
    "--home-focus-ring": "rgba(101, 87, 232, .4)",
}
CONSUMERS = {
    (".padiem-home-brand-mark", "color"): "var(--home-on-accent)",
    (".padiem-home-gate-action", "color"): "var(--home-on-accent)",
    (".padiem-home-card-action", "color"): "var(--home-on-accent)",
    (".padiem-home-body :focus-visible", "outline"): "3px solid var(--home-focus-ring)",
}


def test_standalone_home_palette_keeps_the_original_values():
    root = root_declarations()
    assert root_token_families()["--home"] == set(PALETTE)
    assert {name: root[name] for name in PALETTE} == PALETTE
    for theme in THEMES:
        assert PALETTE.keys().isdisjoint(theme_declarations(theme)), theme


def test_home_reads_each_token_in_its_existing_paint_declaration():
    rules = parse_rules(sheet("padiem-home.css"))
    uses = [
        ((selector, prop), value, rule.media)
        for rule in rules
        for selector in rule.selectors
        for prop, value in rule.declarations.items()
        if "var(--home-" in value
    ]
    assert len(uses) == len(CONSUMERS)
    assert {key: value for key, value, _media in uses} == CONSUMERS
    assert all(media is None for _key, _value, media in uses)
