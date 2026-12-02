"""Connected tiles use the existing success ink, not a source-text contract.

#8873 follow-up: the fixed blue-green ink measured 2.03:1 on the dark card, so
the dark surfaces take the theme's own success ink while every light theme
keeps the reviewed standalone ink.
"""

from css_rules import declaration, find_rules_with_selector, parse_rules, rule_selector_list_contains, rules_for_sheet
from _support import contrast_repair_source as source
from _support.claw_static import sheet as raw_sheet

CONNECTED_STATUS = (
    '#connectorsViewBody .capability-card[data-connector-status="connected"]'
    " .connector-tile-status"
)
AA = 4.5


def test_connected_tile_uses_existing_success_rule() -> None:
    selector = '#connectorsViewBody .capability-card[data-connector-status="connected"]'
    rules = find_rules_with_selector(rules_for_sheet("standalone-views.css"), selector + " .connector-tile-status")
    rules = [rule for rule in rules if rule.media is None]
    assert len(rules) == 1
    assert rule_selector_list_contains(rules[0], selector + " .capability-workspace")
    assert declaration(rules[0], "color") == (
        "light-dark(var(--standalone-connected-text), var(--success))"
    )


def _color_scheme(theme: str) -> str:
    """Read the exact shared scheme consumer rather than the old theme block."""
    groups = {
        "light": ('html:is([data-theme="light"],[data-theme="padiem-home"])', "light"),
        "padiem-home": ('html:is([data-theme="light"],[data-theme="padiem-home"])', "light"),
        "dark": ('html:is([data-theme="dark"],[data-theme="cinematic"])', "dark"),
        "cinematic": ('html:is([data-theme="dark"],[data-theme="cinematic"])', "dark"),
    }
    if theme in groups:
        selector, expected = groups[theme]
        rules = [
            rule for rule in parse_rules(raw_sheet("padiem-themes.css"))
            if rule.media is None and rule.selectors == [selector]
        ]
        assert len(rules) == 1, (theme, selector, rules)
        assert rules[0].declarations == {"color-scheme": expected}, theme
        return expected
    assert theme == "padiem-glass", theme
    rules = [
        rule for rule in parse_rules(raw_sheet("padiem-glass.css"))
        if rule.media is None
        and rule.selectors == ['html[data-theme="padiem-glass"]']
    ]
    assert len(rules) == 1
    assert rules[0].declarations["color-scheme"] == "light"
    return "light"


def _card_surface(theme: str) -> tuple:
    """The card fill the status line is painted on (glass owns its own --card-bg)."""
    if theme == "padiem-glass":
        blocks = [rule for rule in parse_rules(raw_sheet("padiem-glass.css"))
                  if rule.media is None and rule.selectors == ['html[data-theme="padiem-glass"]']]
        assert len(blocks) == 1
        fill = source.resolve(theme, blocks[0].declarations["--card-bg"])
    else:
        fill = source.resolve(theme, "var(--card-bg)")
    return source.over(fill, source.resolve(theme, "var(--bg)"))


def test_connected_ink_clears_aa_on_every_theme_card() -> None:
    measured = {}
    for theme in source.THEMES:
        branch = ("var(--standalone-connected-text)" if _color_scheme(theme) == "light"
                  else "var(--success)")
        ink = source.resolve(theme, branch)
        measured[theme] = round(source.contrast(ink, _card_surface(theme)), 2)
    failing = {theme: value for theme, value in measured.items() if value < AA}
    assert not failing, measured