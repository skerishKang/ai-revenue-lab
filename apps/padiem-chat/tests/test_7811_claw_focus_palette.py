"""#7811: Claw connection and starter colors keep their original paint roles."""

from collections import Counter

from _support.calendar_palette import THEMES, root_declarations, root_token_families, theme_declarations
from _support.claw_static import sheet
from css_rules import parse_rules

PREFIX = "--claw-focus-layout-"
PALETTE = {
    "toggle-shadow": "rgba(0,0,0,.15)",
    "pc-online-ink": "#168044",
    "connected-ink": "#147d42",
    "connected-surface": "rgba(26, 163, 81, .19)",
    "pc-connected-glow": "rgba(26, 163, 81, .34)",
    "starter-icon-surface": "rgba(34, 46, 57, .10)",
    "starter-icon-edge": "rgba(255, 255, 255, .42)",
    "starter-icon-ink": "#2d4557",
}
CARD = '.app-shell[data-state="claw"] .claw-home-card'
PC = CARD + '[data-claw-card="computer"]'
TOGGLE_ON = '.claw-connection-toggle[data-connection-state="on"] .claw-state-on'
TOGGLE_OFF = '.claw-connection-toggle[data-connection-state="off"] .claw-state-off'
ICON = ('.app-shell[data-state="claw"] .claw-workspace[data-view="general"] '
        '~ .conversation .claw-home-card .starter-icon')
PAINT = {
    TOGGLE_ON: {"box-shadow": f"0 1px 4px var({PREFIX}toggle-shadow)"},
    TOGGLE_OFF: {"box-shadow": f"0 1px 4px var({PREFIX}toggle-shadow)"},
    PC + '[data-pc-phase="online"] .claw-pc-status': {"color": f"var({PREFIX}pc-online-ink)"},
    f"{PC} {TOGGLE_ON}": {
        "color": f"var({PREFIX}connected-ink)",
        "background": f"var({PREFIX}connected-surface)",
        "box-shadow": f"0 0 8px var({PREFIX}pc-connected-glow)",
    },
    f"{CARD} {TOGGLE_ON}": {
        "color": f"var({PREFIX}connected-ink)",
        "background": f"var({PREFIX}connected-surface)",
    },
    ICON: {
        "background": f"var({PREFIX}starter-icon-surface)",
        "border": f"1px solid var({PREFIX}starter-icon-edge)",
        "color": f"var({PREFIX}starter-icon-ink)",
    },
}


def test_root_claw_colors_keep_exact_values_and_the_family_digest():
    values = {PREFIX + name: value for name, value in PALETTE.items()}
    root = root_declarations()
    assert root_token_families()[PREFIX[:-1]] == set(values)
    assert {name: root[name] for name in values} == values
    for theme in THEMES:
        assert values.keys().isdisjoint(theme_declarations(theme)), theme


def test_each_claw_color_stays_in_its_original_selector_and_property():
    rules = parse_rules(sheet("claw-focus-layout.css"))
    uses = Counter(
        (selector, prop, value, rule.media)
        for rule in rules
        for selector in rule.selectors
        for prop, value in rule.declarations.items()
        if f"var({PREFIX}" in value
    )
    assert uses == Counter(
        (selector, prop, value, None)
        for selector, declarations in PAINT.items()
        for prop, value in declarations.items()
    )
