"""Account avatar colour ownership and the existing sidebar palette contract."""

from __future__ import annotations

import re

from _support.calendar_palette import theme_declarations, tokens as token_values
from _support.claw_static import sheet as _sheet
from css_rules import parse_rules

NEW_TOKENS = {
    "--sidebar-utility-avatar-ink": "#17324a",
    "--sidebar-utility-avatar-edge": "#52677a",
    "--sidebar-utility-expired-ink": "#7f1d1d",
}

REUSED_TOKENS = frozenset({
    "--editorial-typing-dot", "--calendar-visual-bg",
})

DECLARATIONS = (
    (".sidebar-bottom .home-link:hover", "background",
     "var(--editorial-typing-dot)", "rgba(255,255,255,.82)"),
    (".account-avatar", "background",
     "var(--calendar-visual-bg)", "rgba(255,255,255,.62)"),
    (".sidebar-account .account-avatar", "color",
     "var(--sidebar-avatar-ink)", "#17324a"),
    (".sidebar-account .account-avatar", "background-color",
     "var(--sidebar-avatar-fill)", "#ffffff"),
    (".sidebar-account .account-avatar", "border-color",
     "var(--sidebar-utility-avatar-edge)", "#52677a"),
    ('.sidebar-account[data-account-state="expired"] .account-avatar', "color",
     "var(--sidebar-utility-expired-ink)", "#7f1d1d"),
)

COLOR_RX = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(", re.I)
VAR_RX = re.compile(r"var\((--[a-zA-Z0-9-]+)\)")


def _rules():
    return parse_rules(_sheet("sidebar.css"))


def test_new_tokens_hold_the_pre_change_literals():
    found, overridden = token_values()
    for name, expected in NEW_TOKENS.items():
        assert found.get(name) == expected, f"{name} = {found.get(name)}"
    assert not (set(NEW_TOKENS) & overridden), "a theme repaints a sidebar-utility token"


def test_reused_tokens_are_defined_in_root_and_not_theme_overridden():
    found, overridden = token_values()
    assert REUSED_TOKENS <= set(found), "a reused token is undefined"
    assert not (REUSED_TOKENS & overridden), "a reused token is repainted by a theme"


def test_every_declaration_reads_the_expected_token_value():
    rules = _rules()
    for selector, prop, after, before in DECLARATIONS:
        values = [r.declarations[prop] for r in rules
                  if selector in r.selectors and prop in r.declarations]
        assert values, (selector, prop)
        assert after in values, (selector, prop, values)
        assert before not in values, (selector, prop, values)


def test_sheet_carries_no_unthemed_color_literals():
    for rule in _rules():
        if rule.media is not None or any("data-theme" in s for s in rule.selectors):
            continue
        for prop, value in rule.declarations.items():
            if prop.startswith("--"):
                continue
            assert not COLOR_RX.search(value), (prop, value)


def test_every_new_token_is_read_by_the_sheet():
    painted = {name for rule in _rules()
               for value in rule.declarations.values()
               for name in VAR_RX.findall(value)}
    root, _ = token_values()
    palette_aliases = {ref for name in painted if name in root
                       for ref in VAR_RX.findall(root[name])}
    assert set(NEW_TOKENS) <= painted | palette_aliases
    assert REUSED_TOKENS <= painted


def test_tokens_are_defined_only_in_the_token_file():
    sheets = {"sidebar.css": _sheet("sidebar.css")}
    try:
        sheets["sidebar-utility.css"] = _sheet("sidebar-utility.css")
    except FileNotFoundError:
        # The legacy filename is retired on the consolidated tree.
        pass

    for filename, css in sheets.items():
        for name in NEW_TOKENS:
            assert not re.search(rf"{re.escape(name)}\s*:", css), (filename, name)


def test_avatar_palette_defaults_reuse_the_original_ink_and_opaque_fill():
    root, overridden = token_values()
    expected = {
        "--sidebar-avatar-fill": "var(--calendar-paper)",
        "--sidebar-avatar-ink": "var(--sidebar-utility-avatar-ink)",
        "--sidebar-avatar-signed-in-fill": "color-mix(in srgb, var(--accent) 12%, transparent)",
        "--sidebar-avatar-signed-in-ink": "var(--sidebar-utility-avatar-ink)",
    }
    assert {name: root.get(name) for name in expected} == expected
    assert root["--calendar-paper"] == "#fff"
    assert "--calendar-paper" not in overridden


def test_signed_in_rule_selects_roles_without_overriding_the_avatar_paint():
    selector = '.sidebar-account[data-account-state="signed_in"] .account-avatar'
    rule, = (rule for rule in _rules() if selector in rule.selectors)
    assert rule.declarations["--sidebar-avatar-fill"] == "var(--sidebar-avatar-signed-in-fill)"
    assert rule.declarations["--sidebar-avatar-ink"] == "var(--sidebar-avatar-signed-in-ink)"
    assert not rule.declarations.keys() & {"background", "background-color", "color"}


def test_avatar_signed_in_ink_reuses_the_dark_and_cinematic_bright_accent():
    # #9797: the signed-in face is a translucent accent wash over the dark
    # sidebar, so the mid --accent ink (#2f6f99) measured 2.89-3.40:1 there;
    # the bright --accent-strong ink is the token meant for text on dark.
    for theme in ("dark", "cinematic"):
        assert theme_declarations(theme)["--sidebar-avatar-signed-in-ink"] == "var(--accent-strong)"
    for theme in ("light", "padiem-home"):
        assert "--sidebar-avatar-signed-in-ink" not in theme_declarations(theme)
        assert "--sidebar-avatar-signed-in-fill" not in theme_declarations(theme)


def test_glass_avatar_face_reuses_only_the_existing_opaque_sidebar_fill():
    theme = theme_declarations("padiem-glass")
    assert theme["--sidebar-avatar-signed-in-fill"] == "var(--sidebar-solid)"
    assert "--sidebar-avatar-signed-in-ink" not in theme
