"""Style contract for #7811 C4 — padiem-themes.css's repeated colours read role tokens.

The pure colour values that repeated in the theme sheet now live in each theme's block of
padiem-tokens.css, and the sheet reads them with var(). A value that itself contains var()
(a calc or a gradient with a token) stays where it is: a custom property that holds var() is
resolved on the element that declares it (html), not on the element that uses it.

The two !important declarations are kept on purpose and are checked by selector here:
the history line outranks padiem-cinematic-workspace.css's own !important of the same text,
and the answer-ink rule outranks a competing colour for .answer-action in light and padiem-home.
"""
from __future__ import annotations

import re

from _support import theme_sheets as sheets

SHEET = "padiem-themes.css"
TOKENS = "padiem-tokens.css"

#: token -> {theme: value}: every role token this pass defines, and the theme blocks that define it.
NEW_TOKENS = {
    "--themes-light-avatar-fill": {"light": "linear-gradient(135deg, #7768ee, #4f40ce)"},
    "--themes-light-white": {"light": "#fff"},
    "--themes-dark-chip-fill": {"dark": "#1b1d21"},
    "--themes-ink-strong": {"dark": "rgba(255,255,255,.92)", "cinematic": "rgba(255,255,255,.92)"},
    "--themes-home-ink-hairline": {"padiem-home": "rgba(26,34,48,.08)"},
    "--themes-home-ink-rule": {"padiem-home": "rgba(26,34,48,.10)"},
    "--themes-home-ink-wash": {"padiem-home": "rgba(26,34,48,.06)"},
    "--themes-home-glass-fill": {"padiem-home": "rgba(255,255,255,.72)"},
    "--themes-home-glass-fill-soft": {"padiem-home": "rgba(255,255,255,.68)"},
    "--themes-home-glass-wash": {"padiem-home": "rgba(255,255,255,.62)"},
    "--themes-home-glint": {"padiem-home": "rgba(255,255,255,.7)"},
    "--themes-home-glint-strong": {"padiem-home": "rgba(255,255,255,.85)"},
    "--themes-home-composer-fill": {
        "padiem-home": "linear-gradient(180deg, rgba(255,255,255,.88), rgba(250,252,255,.78))"},
}

COLOUR = re.compile(r"#[0-9a-fA-F]{3,8}\b|rgba?\([^()]*\)")


def _norm(text: str) -> str:
    return " ".join(text.split())


def test_each_new_token_lives_in_its_theme_blocks_with_the_painted_value():
    for token, by_theme in NEW_TOKENS.items():
        for theme, value in by_theme.items():
            assert sheets.token_value(theme, token) == value, (token, theme)


def test_no_new_token_is_defined_outside_its_themes():
    all_themes = ("light", "dark", "cinematic", "padiem-home", "padiem-glass")
    for token, by_theme in NEW_TOKENS.items():
        for theme in all_themes:
            if theme in by_theme:
                continue
            assert sheets.token_value(theme, token) is None, (token, theme)


def test_each_role_token_reaches_its_original_consumer():
    reads = {}
    for rule in sheets.rules(SHEET):
        for decl in rule.decls:
            for token in NEW_TOKENS:
                if re.search(rf"var\({re.escape(token)}\)", decl.value):
                    reads[token] = reads.get(token, 0) + 1
    badge_fill = "--themes-home-glass-wash"
    assert set(reads) == set(NEW_TOKENS) - {badge_fill}
    assert sheets.token_value("padiem-home", "--editorial-status-badge-surface") == f"var({badge_fill})"
    badge = sheets.rules_with_selector("padiem-editorial.css", ".demo-label")
    assert [sheets.decl_map(rule)["background"] for rule in badge] == [
        "var(--editorial-status-badge-surface, var(--surface-veil-faint))"
    ]


def test_no_colour_literal_repeats_in_a_declaration_of_the_sheet():
    counts: dict[str, int] = {}
    for rule in sheets.rules(SHEET):
        for decl in rule.decls:
            for match in COLOUR.finditer(decl.value):
                key = _norm(match.group(0)).replace(" ", "")
                counts[key] = counts.get(key, 0) + 1
    repeated = {literal: n for literal, n in counts.items() if n >= 2}
    assert repeated == {}, repeated


def test_exactly_two_important_declarations_remain_and_they_are_the_two_documented_ones():
    flagged = [
        (_norm(rule.selector), decl.prop)
        for rule in sheets.rules(SHEET)
        for decl in rule.decls if decl.important
    ]
    assert len(flagged) == 2, flagged
    assert any(selector.endswith('.sidebar .history-empty') for selector, _prop in flagged), flagged
    assert any(selector.endswith('.reference-note') for selector, _prop in flagged), flagged


def test_the_sheet_keeps_its_rule_count():
    # C3 absorbed two bright-theme preparation badge overrides into their component.
    assert not sheets.rules_with_selector(SHEET, ".demo-label")
    assert len(sheets.rules(SHEET)) == 85
