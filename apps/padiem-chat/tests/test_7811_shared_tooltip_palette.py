"""#7811 shared tooltip palette migration: all original values remain pinned."""
from _support.calendar_palette import root_token_families, root_declarations, theme_declarations
from _support.claw_static import sheet
from css_rules import parse_rules

ROOT = {
    "--shared-tooltip-bg": "rgba(56, 65, 74, .92)",
    "--shared-tooltip-text": "#fff",
    "--shared-tooltip-border": "var(--line-veil-mist)",
    "--shared-tooltip-shadow": "0 6px 18px rgba(17, 25, 33, .22), inset 0 1px 0 rgba(255, 255, 255, .16)",
}
LIGHT = {
    "--shared-tooltip-bg": "rgba(255, 255, 255, .94)",
    "--shared-tooltip-text": "var(--text-deep-ink)",
    "--shared-tooltip-border": "rgba(26, 34, 48, .10)",
    "--shared-tooltip-shadow": "0 6px 18px rgba(26, 34, 48, .12), inset 0 1px 0 rgba(255, 255, 255, .8)",
}
CINEMATIC = {
    "--shared-tooltip-bg": "rgba(18, 22, 28, .92)",
    "--shared-tooltip-border": "rgba(255, 255, 255, .28)",
}
PAINT = {
    "background": "var(--shared-tooltip-bg)",
    "color": "var(--shared-tooltip-text)",
    "border": "1px solid var(--shared-tooltip-border)",
    "box-shadow": "var(--shared-tooltip-shadow)",
}

def test_exact_root_palette_and_family_digest():
    root = root_declarations()
    assert {key: root.get(key) for key in ROOT} == ROOT
    assert root_token_families()["--shared-tooltip"] == set(ROOT)

def test_theme_values_and_absent_overrides_are_pinned():
    for theme in ("light", "dark", "padiem-glass", "cinematic", "padiem-home"):
        values = theme_declarations(theme)
        expected = LIGHT if theme in ("light", "padiem-home") else CINEMATIC if theme == "cinematic" else {}
        actual = {k: v for k, v in values.items() if k in ROOT}
        assert actual == expected, theme

def test_sheet_only_consumes_color_tokens_without_theme_selectors():
    rules = parse_rules(sheet("shared-tooltip.css"))
    chip = [r for r in rules if ".padiem-tooltip" in r.selectors and len(r.selectors) == 1 and r.media is None]
    assert len(chip) == 1
    for name, value in PAINT.items():
        assert chip[0].declarations.get(name) == value
    assert not any('data-theme' in selector for rule in rules for selector in rule.selectors)
    assert not any('!important' in value for rule in rules for value in rule.declarations.values())
